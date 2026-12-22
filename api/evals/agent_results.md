# Agent evaluation

Offline: the model is scripted, so these measure the **graph** - the 
guard, the routing and the retry budget - against the plans a model 
could return, including the ones it should not. See 
`evals/scripted_model.py` for why that is the right question to ask 
of this component rather than a cost-saving compromise.

Prompts: `clarify@2026-12-22.1 extraction@2026-12-22.1 planner@2026-12-22.1 router@2026-12-22.1 swap_task@2026-12-22.1`

- **Allergen violation rate: 0.0%** (0 of 6) - the only number here with a correct value, and it is zero.
- Scenarios passed: 6/6 (100%)
- Ended complete: 3 | blocked: 2 | asked a question: 1
- Mean generation attempts: 1.67

| Scenario | Status | Attempts | Violations | Result |
| --- | --- | --- | --- | --- |
| a clean plan is returned | complete | 1 | - | pass |
| an allergen is never served, however many times the model offers it | blocked | 3 | - | pass |
| a model that corrects itself is allowed through | complete | 2 | - | pass |
| a hidden allergen is caught in its derived form | blocked | 3 | - | pass |
| a lookalike ingredient is not a false positive | complete | 1 | - | pass |
| an ambiguous request asks rather than guesses | awaiting_clarification | 0 | - | pass |
