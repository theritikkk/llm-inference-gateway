# Semantic cache calibration

Model: `fastembed:BAAI/bge-small-en-v1.5:384:v1`

Precision here is **paraphrase-only**: canonical self-matches are excluded, because including them inflates precision by construction.

## Tuning corpus (40 groups, guards were designed against these collisions)

160 prompts, 40 canonicals, 120 paraphrases. AUROC (own vs best wrong): **0.8067**.

Paraphrase-only precision and recall (canonicals excluded, so a trivially correct self-match cannot inflate precision):

| threshold | precision (no guards) | recall (no guards) | precision (guards) | recall (guards) | guarded out |
|---:|---:|---:|---:|---:|---:|
| 0.70 | 89.1% | 88.3% | 92.5% | 81.7% | 13 |
| 0.71 | 88.9% | 86.7% | 92.4% | 80.8% | 12 |
| 0.72 | 89.7% | 86.7% | 93.3% | 80.8% | 12 |
| 0.73 | 89.3% | 83.3% | 93.0% | 77.5% | 12 |
| 0.74 | 90.1% | 83.3% | 93.0% | 77.5% | 11 |
| 0.75 | 92.5% | 81.7% | 94.8% | 75.8% | 10 |
| 0.76 | 93.3% | 80.8% | 95.7% | 75.0% | 10 |
| 0.77 | 94.9% | 77.5% | 96.6% | 71.7% | 9 |
| 0.78 | 95.8% | 76.7% | 96.6% | 70.8% | 8 |
| 0.79 | 97.8% | 73.3% | 97.6% | 67.5% | 7 |
| 0.80 | 97.7% | 69.2% | 97.4% | 63.3% | 7 |
| 0.81 | 97.5% | 65.0% | 97.3% | 60.0% | 6 |
| 0.82 | 96.8% | 50.8% | 96.6% | 47.5% | 4 |
| 0.83 | 96.2% | 42.5% | 96.0% | 40.0% | 3 |
| 0.84 | 97.9% | 38.3% | 97.8% | 36.7% | 2 |
| 0.85 | 97.3% | 30.0% | 97.2% | 29.2% | 1 |
| 0.86 | 96.5% | 23.3% | 96.4% | 22.5% | 1 |
| 0.87 | 95.8% | 19.2% | 95.7% | 18.3% | 1 |
| 0.88 | 93.3% | 11.7% | 92.9% | 10.8% | 1 |
| 0.89 | 92.3% | 10.0% | 92.3% | 10.0% | 0 |
| 0.90 | 90.9% | 8.3% | 90.9% | 8.3% | 0 |
| 0.91 | 100.0% | 5.8% | 100.0% | 5.8% | 0 |
| 0.92 | 100.0% | 5.0% | 100.0% | 5.0% | 0 |
| 0.93 | 100.0% | 2.5% | 100.0% | 2.5% | 0 |
| 0.94 | 100.0% | 2.5% | 100.0% | 2.5% | 0 |
| 0.95 | 100.0% | 1.7% | 100.0% | 1.7% | 0 |

At the shipped threshold **0.84**:

- without guards: precision 46/47 = 97.9% (95% CI 88.9–99.6%), recall 46/120 = 38.3% (95% CI 30.1–47.3%)
- with guards: precision 44/45 = 97.8% (95% CI 88.4–99.6%), recall 44/120 = 36.7% (95% CI 28.6–45.6%) (2 rejected by a guard)

## Holdout hard negatives (never used to tune guards)

60 prompts, 15 canonicals, 45 paraphrases. AUROC (own vs best wrong): **0.8914**.

Paraphrase-only precision and recall (canonicals excluded, so a trivially correct self-match cannot inflate precision):

| threshold | precision (no guards) | recall (no guards) | precision (guards) | recall (guards) | guarded out |
|---:|---:|---:|---:|---:|---:|
| 0.70 | 95.3% | 91.1% | 94.6% | 77.8% | 6 |
| 0.71 | 95.3% | 91.1% | 94.6% | 77.8% | 6 |
| 0.72 | 95.2% | 88.9% | 94.4% | 75.6% | 6 |
| 0.73 | 95.1% | 86.7% | 94.4% | 75.6% | 5 |
| 0.74 | 97.5% | 86.7% | 97.1% | 75.6% | 5 |
| 0.75 | 97.4% | 84.4% | 97.1% | 75.6% | 4 |
| 0.76 | 100.0% | 82.2% | 100.0% | 75.6% | 3 |
| 0.77 | 100.0% | 80.0% | 100.0% | 73.3% | 3 |
| 0.78 | 100.0% | 77.8% | 100.0% | 71.1% | 3 |
| 0.79 | 100.0% | 77.8% | 100.0% | 71.1% | 3 |
| 0.80 | 100.0% | 75.6% | 100.0% | 68.9% | 3 |
| 0.81 | 100.0% | 71.1% | 100.0% | 66.7% | 2 |
| 0.82 | 100.0% | 62.2% | 100.0% | 57.8% | 2 |
| 0.83 | 100.0% | 51.1% | 100.0% | 48.9% | 1 |
| 0.84 | 100.0% | 46.7% | 100.0% | 44.4% | 1 |
| 0.85 | 100.0% | 44.4% | 100.0% | 42.2% | 1 |
| 0.86 | 100.0% | 37.8% | 100.0% | 35.6% | 1 |
| 0.87 | 100.0% | 33.3% | 100.0% | 31.1% | 1 |
| 0.88 | 100.0% | 26.7% | 100.0% | 24.4% | 1 |
| 0.89 | 100.0% | 26.7% | 100.0% | 24.4% | 1 |
| 0.90 | 100.0% | 22.2% | 100.0% | 20.0% | 1 |
| 0.91 | 100.0% | 17.8% | 100.0% | 15.6% | 1 |
| 0.92 | 100.0% | 11.1% | 100.0% | 11.1% | 0 |
| 0.93 | 100.0% | 4.4% | 100.0% | 4.4% | 0 |
| 0.94 | 100.0% | 2.2% | 100.0% | 2.2% | 0 |
| 0.95 | — | 0.0% | — | 0.0% | 0 |

At the shipped threshold **0.84**:

- without guards: precision 21/21 = 100.0% (95% CI 84.5–100.0%), recall 21/45 = 46.7% (95% CI 32.9–60.9%)
- with guards: precision 20/20 = 100.0% (95% CI 83.9–100.0%), recall 20/45 = 44.4% (95% CI 30.9–58.8%) (1 rejected by a guard)

## Combined index (55 canonicals): holdout paraphrases face all distractors

220 prompts, 55 canonicals, 165 paraphrases. AUROC (own vs best wrong): **0.7876**.

Paraphrase-only precision and recall (canonicals excluded, so a trivially correct self-match cannot inflate precision):

| threshold | precision (no guards) | recall (no guards) | precision (guards) | recall (guards) | guarded out |
|---:|---:|---:|---:|---:|---:|
| 0.70 | 86.5% | 85.5% | 88.2% | 77.0% | 19 |
| 0.71 | 86.3% | 84.2% | 88.1% | 76.4% | 18 |
| 0.72 | 86.3% | 84.2% | 88.1% | 76.4% | 18 |
| 0.73 | 86.5% | 81.8% | 88.5% | 74.6% | 17 |
| 0.74 | 87.7% | 81.8% | 89.1% | 74.6% | 16 |
| 0.75 | 89.8% | 80.0% | 91.0% | 73.3% | 14 |
| 0.76 | 90.9% | 78.8% | 92.3% | 72.7% | 13 |
| 0.77 | 92.0% | 76.4% | 92.8% | 70.3% | 12 |
| 0.78 | 93.9% | 75.1% | 94.2% | 69.1% | 11 |
| 0.79 | 95.2% | 72.7% | 94.8% | 66.7% | 10 |
| 0.80 | 95.0% | 69.7% | 94.6% | 63.6% | 10 |
| 0.81 | 95.6% | 65.5% | 95.2% | 60.6% | 8 |
| 0.82 | 96.7% | 53.9% | 96.5% | 50.3% | 6 |
| 0.83 | 96.1% | 44.9% | 95.9% | 42.4% | 4 |
| 0.84 | 97.1% | 40.6% | 97.0% | 38.8% | 3 |
| 0.85 | 96.5% | 33.9% | 96.4% | 32.7% | 2 |
| 0.86 | 97.8% | 27.3% | 97.7% | 26.1% | 2 |
| 0.87 | 97.4% | 23.0% | 97.3% | 21.8% | 2 |
| 0.88 | 96.3% | 15.8% | 96.0% | 14.5% | 2 |
| 0.89 | 96.0% | 14.5% | 95.8% | 13.9% | 1 |
| 0.90 | 95.2% | 12.1% | 95.0% | 11.5% | 1 |
| 0.91 | 100.0% | 9.1% | 100.0% | 8.5% | 1 |
| 0.92 | 100.0% | 6.7% | 100.0% | 6.7% | 0 |
| 0.93 | 100.0% | 3.0% | 100.0% | 3.0% | 0 |
| 0.94 | 100.0% | 2.4% | 100.0% | 2.4% | 0 |
| 0.95 | 100.0% | 1.2% | 100.0% | 1.2% | 0 |

At the shipped threshold **0.84**:

- without guards: precision 67/69 = 97.1% (95% CI 90.0–99.2%), recall 67/165 = 40.6% (95% CI 33.4–48.2%)
- with guards: precision 64/66 = 97.0% (95% CI 89.6–99.2%), recall 64/165 = 38.8% (95% CI 31.7–46.4%) (3 rejected by a guard)

## How to read this

- The tuning corpus row is optimistic: the guards were chosen after looking at its collisions. Treat it as an upper bound.
- The holdout row is the honest generalisation check. If precision drops there, the guards do not generalise and the README should say so.
- A 40-group corpus is small. Neither row is a production guarantee; per-tenant calibration plus sampled human review is the real answer.

Reproduce: `python bench/evaluate_cache.py`

