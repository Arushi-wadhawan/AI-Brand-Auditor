# Hand-labelling the AI tasks

How often the model's verdicts are right, measured by a person. Up to 20 items per task.

```powershell
.\.venv\Scripts\python.exe -m evals.export      # pick items from the latest run of each site
.\.venv\Scripts\python.exe -m evals.label       # label them in the terminal
.\.venv\Scripts\python.exe -m evals.agreement   # write the rates to evals/agreement.json
```

The labeller shows one item at a time: the question, the model's verdict and quote, and the
passages the model was shown. Judge **only from those passages**: the model saw nothing else.
Type `c` (correct), `i` (incorrect), `s` (skip: can't tell), `b` (back one) or `q` (quit).
A note can follow the letter: `i the policy is in p-3-2`. Answers are saved immediately, so
you can stop and come back; `evals.export` keeps existing labels.

Quotes have already been checked word for word by code, so don't check spelling or exact
wording. Judge the meaning.

## What "correct" means

| Task | Correct when |
|---|---|
| brand_clarity | The verdict (stated / not stated) is right for these passages, and a "stated" answer is a fair summary of its quote. "Not stated" is correct only if no passage says it directly. |
| buyer_questions | "Answered": the quote really answers the question (a partial answer is fine). "Not answered": none of the passages answers it. |
| fact_consistency, fact | Entity, variant, attribute and value match the quote, e.g. the price belongs to that product, and a sale price is not labelled as the original price. |
| fact_consistency, conflict | The pages really give different values for the same thing (same product, same variant). Incorrect if the values are for different variants or one is a sale price. |
| claim_support | It is a real claim worth evidence, and the verdict is right: "supported" only if a passage gives a source, study, certificate, award source or measured figure; "not supported" if none does. |

Mark an item incorrect if any part is wrong. Use a note to say which.

## Files

- `labels/<task>.jsonl`: the exported items with your labels (committed).
- `agreement.json`: correct / labelled per task, with the prompt versions labelled.
  A rate belongs to those prompt versions; after a prompt change, export and label again.
