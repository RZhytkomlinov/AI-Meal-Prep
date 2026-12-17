# Retrieval evaluation

40 questions over 23 recipes.

| mode | queries | hit_at_1 | hit_at_5 | recall_at_3 | recall_at_5 | recall_at_10 | precision_at_5 | mrr | ndcg_at_5 | ndcg_at_10 |
|---|---|---|---|---|---|---|---|---|---|---|
| keyword | 40 | 0.825 | 0.925 | 0.8396 | 0.8917 | 0.9042 | 0.275 | 0.8646 | 0.8536 | 0.8584 |
| vector | 40 | 0.925 | 1.0 | 0.9563 | 0.9708 | 1.0 | 0.31 | 0.9583 | 0.9388 | 0.9524 |
| hybrid | 40 | 0.9 | 1.0 | 0.9146 | 0.975 | 1.0 | 0.31 | 0.9321 | 0.9303 | 0.9416 |

## Allergen filter cases

All 10 passed.

## Worst queries (vector)

- `q05` 'cilantro chicken curry': MRR 0.33, missed: -
- `q23` 'noodles': MRR 0.50, missed: -
- `q35` 'fish for two people': MRR 0.50, missed: -
- `q27` 'sesame': MRR 1.00, missed: -
- `q16` 'seafood dinner': MRR 1.00, missed: -
