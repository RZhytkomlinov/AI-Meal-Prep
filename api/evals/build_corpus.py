"""
Generates the evaluation corpus as markdown files in ``evals/corpus``.

A synthetic corpus rather than scraped recipes: the files are committed, so
evaluation numbers are reproducible, and nobody else's copyrighted recipe text
ends up in the repository.

The set is built to be *hard* in specific ways, because a corpus where every
query has one obvious lexical match measures nothing:

* near-duplicates (three chicken curries) so ranking has to discriminate
* vocabulary gaps ("aubergine" vs "eggplant", "coriander" vs "cilantro") that
  only vector search bridges
* hidden allergens (worcestershire contains fish, miso contains soy) so the
  allergen filter is exercised
* decoys for the substring bug (coconut, nutmeg, butternut) that a naive
  "nut" match would wrongly flag

Run: ``python -m evals.build_corpus``
"""

from __future__ import annotations

from pathlib import Path

CORPUS_DIR = Path(__file__).parent / "corpus"

RECIPES: dict[str, str] = {
    "spaghetti-carbonara": """# Spaghetti Carbonara

Classic Roman pasta. Serves 4. Ready in 20 minutes.

## Ingredients
- 400g spaghetti
- 150g guanciale, diced
- 4 egg yolks
- 60g pecorino romano, grated
- freshly cracked black pepper

## Method
Boil the spaghetti in well-salted water until al dente.
Render the guanciale in a dry pan until the fat runs and the edges crisp.
Beat the yolks with the pecorino and a lot of pepper.
Drain the pasta, reserving a cup of water. Off the heat, toss everything
together, loosening with pasta water until glossy.

## Notes
Never add cream. The sauce is emulsified egg and cheese.
""",
    "cacio-e-pepe": """# Cacio e Pepe

Three ingredients, no room to hide. Serves 2. Ready in 15 minutes.

## Ingredients
- 200g tonnarelli or spaghetti
- 100g pecorino romano, finely grated
- 2 tsp black peppercorns, cracked

## Method
Toast the cracked pepper in a dry pan until fragrant.
Cook the pasta until just shy of al dente.
Make a paste with the pecorino and a little cool pasta water, then combine
off the heat with the pasta and more water until creamy.

## Notes
Heat is the enemy. Work the cheese off the flame or it will clump.
""",
    "thai-green-curry": """# Thai Green Curry with Chicken

Serves 4. Ready in 30 minutes.

## Ingredients
- 3 tbsp green curry paste
- 400ml coconut milk
- 500g chicken thigh, sliced
- 1 tbsp fish sauce
- 1 tsp palm sugar
- 100g thai aubergine, quartered
- large handful thai basil

## Method
Fry the paste in the thick part of the coconut milk until the oil splits.
Add the chicken and seal, then the rest of the coconut milk.
Simmer 15 minutes, add the aubergine for the last 8.
Season with fish sauce and palm sugar. Finish with basil off the heat.

## Notes
Thai aubergine is the small round sort. Regular eggplant works, cut smaller.
""",
    "chicken-tikka-masala": """# Chicken Tikka Masala

Serves 4. Ready in 50 minutes plus marinating.

## Ingredients
- 700g chicken breast, cubed
- 200g full-fat yoghurt
- 2 tbsp garam masala
- 400g tinned tomatoes
- 150ml double cream
- 3 cloves garlic
- thumb of ginger
- fresh coriander to finish

## Method
Marinate the chicken in yoghurt and half the spices for at least two hours.
Grill or pan-char the chicken until just cooked.
Fry garlic, ginger and remaining spices, add tomatoes, simmer 20 minutes.
Blend smooth, stir in cream, return the chicken.

## Notes
Cilantro and coriander leaf are the same herb under two names.
""",
    "japanese-curry-rice": """# Japanese Curry Rice

Mild, thick and sweet. Serves 4. Ready in 45 minutes.

## Ingredients
- 500g chicken thigh
- 2 onions, sliced thick
- 2 carrots, chunked
- 2 potatoes, chunked
- 2 tbsp plain flour
- 2 tbsp curry powder
- 1 tbsp soy sauce
- 1 tsp honey
- 800ml chicken stock

## Method
Brown the chicken, soften the onions until sweet.
Stir in flour and curry powder to make a roux, cook out two minutes.
Add stock gradually, then the root vegetables. Simmer until tender.
Finish with soy sauce and honey. Serve over short-grain rice.
""",
    "miso-glazed-salmon": """# Miso Glazed Salmon

Serves 2. Ready in 20 minutes.

## Ingredients
- 2 salmon fillets
- 2 tbsp white miso paste
- 1 tbsp mirin
- 1 tbsp sake
- 1 tsp sesame oil
- 1 tsp toasted sesame seeds
- spring onion to garnish

## Method
Whisk the miso, mirin, sake and sesame oil into a loose glaze.
Marinate the salmon 15 minutes, no longer or it cures.
Grill skin-side down, then glaze and finish under a high heat until caught.

## Notes
Miso is fermented soybean. Not soy-free.
""",
    "chickpea-spinach-stew": """# Chickpea and Spinach Stew

Vegan, cheap and fast. Serves 4. Ready in 25 minutes.

## Ingredients
- 2 tins chickpeas, drained
- 200g spinach
- 400g tinned tomatoes
- 1 onion, diced
- 4 cloves garlic
- 2 tsp smoked paprika
- 1 tsp cumin
- 2 tbsp olive oil

## Method
Soften the onion, add garlic and spices until fragrant.
Add tomatoes and chickpeas, simmer 15 minutes until thickened.
Fold the spinach through in handfuls until wilted.

## Notes
Crush a quarter of the chickpeas against the pan to thicken the sauce.
""",
    "red-lentil-dal": """# Red Lentil Dal

Vegan. Serves 4. Ready in 30 minutes.

## Ingredients
- 300g red lentils, rinsed
- 1 tin coconut milk
- 2 tsp turmeric
- 2 tsp cumin seeds
- 1 onion, finely diced
- 3 cloves garlic
- 1 green chilli
- juice of a lime

## Method
Simmer the lentils with turmeric until collapsed, about 20 minutes.
Separately bloom the cumin in oil, add onion, garlic and chilli, fry until
golden, then stir the whole lot through the lentils.
Finish with lime.

## Notes
Coconut is a drupe, not a tree nut. Safe for most nut allergies.
""",
    "butternut-squash-soup": """# Roast Butternut Squash Soup

Vegetarian. Serves 4. Ready in 50 minutes.

## Ingredients
- 1 butternut squash, cubed
- 1 onion, quartered
- 3 cloves garlic
- 800ml vegetable stock
- 100ml double cream
- grating of nutmeg
- olive oil

## Method
Roast the squash, onion and garlic at 200C for 35 minutes until caramelised.
Blend with hot stock until smooth.
Stir in cream and a little nutmeg.

## Notes
Butternut and nutmeg both contain the letters "nut" and neither is a nut.
""",
    "mushroom-risotto": """# Mushroom Risotto

Vegetarian. Serves 4. Ready in 40 minutes.

## Ingredients
- 300g arborio rice
- 400g mixed mushrooms, torn
- 1 litre hot vegetable stock
- 150ml dry white wine
- 1 onion, finely diced
- 60g parmesan
- 50g butter

## Method
Fry the mushrooms hard in batches so they colour rather than steam.
Soften the onion, toast the rice until translucent at the edges.
Add the wine, let it absorb, then stock a ladle at a time for 18 minutes.
Beat in butter, parmesan and the mushrooms off the heat.
""",
    "aubergine-parmigiana": """# Aubergine Parmigiana

Vegetarian. Serves 6. Ready in 90 minutes.

## Ingredients
- 3 large aubergines, sliced
- 700g passata
- 250g mozzarella, torn
- 80g parmesan
- fresh basil
- olive oil

## Method
Salt the aubergine slices 30 minutes, pat dry, then griddle until charred.
Layer with passata, mozzarella, basil and parmesan.
Bake at 180C for 40 minutes until bubbling, rest 15 minutes before cutting.

## Notes
Aubergine and eggplant are the same vegetable. Despite the name, no egg.
""",
    "shakshuka": """# Shakshuka

Serves 2. Ready in 25 minutes.

## Ingredients
- 4 eggs
- 400g tinned tomatoes
- 1 red pepper, sliced
- 1 onion, sliced
- 2 tsp cumin
- 1 tsp smoked paprika
- 100g feta
- parsley

## Method
Soften the onion and pepper, add spices, then tomatoes.
Simmer until jammy, about 12 minutes.
Make wells, crack in the eggs, cover and cook until the whites set.
Crumble over feta and parsley.
""",
    "pad-thai": """# Pad Thai

Serves 2. Ready in 20 minutes.

## Ingredients
- 200g flat rice noodles
- 150g prawns
- 2 eggs
- 3 tbsp tamarind paste
- 2 tbsp fish sauce
- 2 tbsp palm sugar
- 60g roasted peanuts, crushed
- 100g beansprouts
- 2 spring onions
- lime wedges

## Method
Soak the noodles until pliable but not soft.
Fry the prawns, push aside, scramble the eggs in the same pan.
Add noodles and the tamarind, fish sauce and sugar mixture, toss hard.
Finish with beansprouts, peanuts, spring onion and lime.
""",
    "beef-rendang": """# Beef Rendang

Serves 6. Ready in 3 hours.

## Ingredients
- 1kg beef shin, cubed
- 400ml coconut milk
- 100g desiccated coconut, toasted
- 6 shallots
- 4 cloves garlic
- 3 lemongrass stalks
- 2 tsp galangal
- 6 dried chillies

## Method
Blend the shallots, garlic, lemongrass, galangal and chillies to a paste.
Fry the paste until deeply fragrant and darkened.
Add beef and coconut milk, simmer uncovered 2.5 hours until nearly dry.
Stir in the toasted coconut for the last 20 minutes.
""",
    "sunday-roast-chicken": """# Sunday Roast Chicken

Serves 4. Ready in 100 minutes.

## Ingredients
- 1 whole chicken, 1.8kg
- 1 lemon
- 1 bulb garlic
- 50g butter
- 1kg potatoes
- thyme
- 2 tbsp plain flour
- 500ml chicken stock

## Method
Butter under the skin, stuff with lemon and garlic, roast at 200C for 80
minutes until the juices run clear.
Parboil the potatoes, rough them up, roast in the fat.
Make gravy from the pan juices with flour and stock.
""",
    "fish-pie": """# Fish Pie

Serves 4. Ready in 60 minutes.

## Ingredients
- 400g white fish, cubed
- 200g smoked haddock
- 200g prawns
- 600ml whole milk
- 50g butter
- 50g plain flour
- 1kg potatoes
- 100g cheddar
- 2 bay leaves

## Method
Poach the fish in the milk with bay leaves, then lift out and strain the milk.
Make a roux with butter and flour, build a white sauce with the poaching milk.
Fold in the fish and prawns, top with mash and cheddar.
Bake at 190C for 30 minutes until golden.
""",
    "caesar-salad": """# Caesar Salad

Serves 2. Ready in 15 minutes.

## Ingredients
- 2 romaine hearts
- 2 egg yolks
- 4 anchovy fillets
- 1 tsp dijon mustard
- 1 tsp worcestershire sauce
- 60g parmesan
- 100g sourdough croutons
- juice of half a lemon

## Method
Pound the anchovies with the mustard, whisk in the yolks, then oil in a thin
stream until thick. Loosen with lemon.
Toss the leaves, croutons and parmesan through the dressing.

## Notes
Worcestershire sauce contains anchovy. This is not a fish-free salad.
""",
    "hummus": """# Hummus

Vegan. Serves 6. Ready in 10 minutes.

## Ingredients
- 2 tins chickpeas, skins slipped
- 120g tahini
- juice of 2 lemons
- 1 clove garlic
- 1 tsp cumin
- iced water

## Method
Blend the tahini and lemon juice first until it seizes and then loosens.
Add chickpeas, garlic and cumin, blending for a full five minutes.
Let down with iced water until it is looser than you think it should be.

## Notes
Tahini is sesame. Hummus is never sesame-free.
""",
    "satay-chicken-skewers": """# Satay Chicken Skewers

Serves 4. Ready in 30 minutes plus marinating.

## Ingredients
- 600g chicken thigh, in strips
- 150g smooth peanut butter
- 200ml coconut milk
- 2 tbsp soy sauce
- 1 tbsp brown sugar
- 1 tsp turmeric
- 2 tsp lemongrass paste

## Method
Marinate the chicken in turmeric, lemongrass and half the soy.
Thread onto skewers and grill hard, turning, until charred at the edges.
Warm the peanut butter with coconut milk, remaining soy and the sugar into a
pourable sauce.

## Notes
Satay is a peanut sauce. The word does not contain "peanut" but the dish is.
""",
    "almond-cake": """# Flourless Almond Cake

Gluten-free. Serves 8. Ready in 60 minutes.

## Ingredients
- 250g ground almonds
- 200g caster sugar
- 4 eggs, separated
- zest of 2 oranges
- 1 tsp baking powder
- 50g flaked almonds

## Method
Beat the yolks with the sugar and zest until pale.
Fold in the ground almonds and baking powder.
Whisk the whites to soft peaks and fold through in thirds.
Scatter flaked almonds, bake at 170C for 40 minutes.

## Notes
Naturally gluten-free, but heavy on tree nuts.
""",
    "banana-oat-pancakes": """# Banana Oat Pancakes

Dairy-free. Serves 2. Ready in 15 minutes.

## Ingredients
- 2 ripe bananas
- 100g oats, blitzed to flour
- 2 eggs
- 1 tsp baking powder
- 150ml oat milk
- pinch of cinnamon

## Method
Blend everything to a thick batter and rest it five minutes.
Cook in a dry non-stick pan over medium heat until bubbles set.

## Notes
Oat milk, not dairy. Oats are often processed alongside wheat, so buy
certified gluten-free oats if that matters.
""",
    "overnight-oats": """# Overnight Oats

Breakfast. Serves 1. Ready in 5 minutes plus overnight.

## Ingredients
- 50g rolled oats
- 150ml milk
- 2 tbsp greek yoghurt
- 1 tsp honey
- handful of berries
- 1 tbsp chia seeds

## Method
Stir everything together, cover, refrigerate overnight.
Top with berries in the morning.
""",
    "vegan-chocolate-mousse": """# Vegan Chocolate Mousse

Vegan, dairy-free. Serves 4. Ready in 15 minutes plus chilling.

## Ingredients
- 200g dark chocolate, 70%
- 400ml aquafaba, the liquid from two tins of chickpeas
- 2 tbsp maple syrup
- pinch of salt

## Method
Melt the chocolate and let it cool to barely warm.
Whisk the aquafaba to stiff peaks, which takes a good ten minutes.
Fold the chocolate through in thirds, losing as little air as possible.
Chill four hours.

## Notes
Dairy-free and egg-free. Check the chocolate for milk solids.
""",
}


def write_corpus(directory: Path = CORPUS_DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for slug, body in RECIPES.items():
        path = directory / f"{slug}.md"
        path.write_text(body, encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    files = write_corpus()
    print(f"Wrote {len(files)} recipe files to {CORPUS_DIR}")
