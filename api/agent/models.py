"""
The planner's domain models.

Previously the week plan was whatever text the model happened to return, and
the guard node called ``json.loads`` on it - which breaks the moment the model
wraps its JSON in a markdown fence, and gives no guarantee about shape even
when it parses. Every meal now has typed ingredients, so ingredient
extraction, allergen checking and grocery aggregation are plain data
operations rather than string handling.

``Quantity`` is deliberately simple: a float plus a free-text unit. Real unit
algebra (grams to cups, by ingredient density) is a much larger problem and
not one this project needs - aggregation only combines quantities that share
a unit, and lists the rest separately.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MEAL_SLOTS = ("breakfast", "lunch", "dinner")
MealSlot = Literal["breakfast", "lunch", "dinner"]


class Ingredient(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="Ingredient name only, no quantity. e.g. 'chicken thigh'")
    quantity: float | None = Field(
        default=None, ge=0, description="Numeric amount, or null if not applicable."
    )
    unit: str | None = Field(
        default=None, description="Unit for the quantity, e.g. g, ml, tbsp, clove. Null if none."
    )

    @field_validator("name", mode="after")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("Ingredient name cannot be empty")
        return cleaned

    @field_validator("unit", mode="after")
    @classmethod
    def _clean_unit(cls, value: str | None) -> str | None:
        return (value or "").strip().lower() or None

    @property
    def key(self) -> tuple[str, str | None]:
        """Grouping key for aggregation: same name and same unit combine."""
        return (self.name, self.unit)

    def display(self) -> str:
        if self.quantity is None:
            return self.name
        amount = int(self.quantity) if self.quantity == int(self.quantity) else self.quantity
        return f"{amount}{self.unit or ''} {self.name}".strip()


class Meal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="The dish name, e.g. 'Spaghetti carbonara'.")
    ingredients: list[Ingredient] = Field(
        default_factory=list, description="Every ingredient the dish needs."
    )
    prep_minutes: int | None = Field(default=None, ge=0, le=1440)
    notes: str | None = Field(default=None, description="One short line, optional.")
    source_recipe_id: str | None = Field(
        default=None,
        description=(
            "If this meal came from one of the user's own recipes, its document "
            "id from search_recipes. Null for a meal you suggested yourself."
        ),
    )

    @field_validator("name", mode="after")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Meal name cannot be empty")
        return cleaned

    def ingredient_lines(self) -> list[str]:
        """Text lines for the allergen guard, which works on ingredient text."""
        return [ingredient.display() for ingredient in self.ingredients]


class DayPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")

    day: str = Field(description=f"One of: {', '.join(DAYS)}")
    breakfast: Meal | None = None
    lunch: Meal | None = None
    dinner: Meal | None = None

    def meals(self) -> list[tuple[MealSlot, Meal]]:
        return [(slot, meal) for slot in MEAL_SLOTS if (meal := getattr(self, slot)) is not None]


class WeekPlan(BaseModel):
    """The structured output the generator is asked for."""

    model_config = ConfigDict(extra="ignore")

    days: list[DayPlan] = Field(default_factory=list, description="One entry per day planned.")
    summary: str | None = Field(
        default=None, description="One or two sentences on the week's theme."
    )

    def all_meals(self) -> list[tuple[str, MealSlot, Meal]]:
        return [(day.day, slot, meal) for day in self.days for slot, meal in day.meals()]

    def all_ingredients(self) -> list[Ingredient]:
        return [
            ingredient for _day, _slot, meal in self.all_meals() for ingredient in meal.ingredients
        ]

    def ingredient_lines(self) -> list[str]:
        """Every ingredient as a text line, for the allergen guard."""
        return [ingredient.display() for ingredient in self.all_ingredients()]

    def source_recipe_ids(self) -> list[str]:
        """Which of the user's recipes this plan actually drew on."""
        return sorted(
            {
                meal.source_recipe_id
                for _day, _slot, meal in self.all_meals()
                if meal.source_recipe_id
            }
        )

    def replace_meal(self, day: str, slot: MealSlot, meal: Meal) -> WeekPlan:
        """Swap one meal, leaving the rest of the week untouched.

        Returns a new plan: mutating graph state in place makes checkpoint
        diffs meaningless.
        """
        days = []
        for existing in self.days:
            if existing.day.lower() == day.lower():
                days.append(existing.model_copy(update={slot: meal}))
            else:
                days.append(existing)
        return self.model_copy(update={"days": days})


class AggregatedIngredient(BaseModel):
    """One shopping-list line, summed across the week."""

    name: str
    quantity: float | None = None
    unit: str | None = None
    # Which meals need it, so a user editing the list can see what they break.
    used_in: list[str] = Field(default_factory=list)

    def display(self) -> str:
        if self.quantity is None:
            return self.name
        amount = (
            int(self.quantity) if self.quantity == int(self.quantity) else round(self.quantity, 2)
        )
        return f"{amount}{self.unit or ''} {self.name}".strip()


class GroceryItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    quantity: float | None = None
    unit: str | None = None
    estimated_price: float | None = None
    used_in: list[str] = Field(default_factory=list)

    def display(self) -> str:
        return AggregatedIngredient(
            name=self.name, quantity=self.quantity, unit=self.unit
        ).display()


class GroceryList(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[GroceryItem] = Field(default_factory=list)
    # Items skipped because they are already in the pantry. Kept rather than
    # dropped silently, so the user can see why something is missing.
    already_in_pantry: list[str] = Field(default_factory=list)
    estimated_total: float = 0.0

    @classmethod
    def priced(
        cls, items: list[GroceryItem], already_in_pantry: list[str] | None = None
    ) -> GroceryList:
        total = sum(item.estimated_price or 0.0 for item in items)
        return cls(
            items=items,
            already_in_pantry=already_in_pantry or [],
            estimated_total=round(total, 2),
        )


def aggregate(plan: WeekPlan) -> list[AggregatedIngredient]:
    """Sum a week's ingredients into one line per name+unit.

    Quantities only combine when the unit matches; "200g flour" and
    "2 cups flour" stay separate lines rather than being silently added
    together. An ingredient with no quantity anywhere stays quantity-less.
    """
    grouped: dict[tuple[str, str | None], AggregatedIngredient] = {}
    usage: dict[tuple[str, str | None], list[str]] = defaultdict(list)

    for day, slot, meal in plan.all_meals():
        label = f"{day} {slot}"
        for ingredient in meal.ingredients:
            key = ingredient.key
            usage[key].append(label)
            existing = grouped.get(key)
            if existing is None:
                grouped[key] = AggregatedIngredient(
                    name=ingredient.name,
                    quantity=ingredient.quantity,
                    unit=ingredient.unit,
                )
            elif ingredient.quantity is not None:
                existing.quantity = (existing.quantity or 0.0) + ingredient.quantity

    for key, aggregated in grouped.items():
        # De-duplicated but order-preserving, so the list reads chronologically.
        seen: set[str] = set()
        aggregated.used_in = [
            label for label in usage[key] if not (label in seen or seen.add(label))
        ]

    return sorted(grouped.values(), key=lambda item: item.name)
