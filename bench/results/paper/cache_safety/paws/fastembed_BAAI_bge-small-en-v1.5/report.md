# Cache safety: paws / `fastembed:BAAI/bge-small-en-v1.5`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.597 / 0.596.
Chosen on dev: guards on {'best_f05': 0.98, 'safe': None}, guards off {'best_f05': 0.98, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.98 | 64.4% | 48.0% | 70.8% | 52.0% [50.1, 53.9] | 59.4% [57.3, 61.4] |
| guards_off:best_f05 @ 0.98 | 64.6% | 48.0% | 71.2% | 52.0% [50.0, 53.9] | 59.6% [57.5, 61.6] |
| guards_on:0.84 @ 0.84 | 99.1% | 43.7% | 99.1% | 56.3% [54.8, 57.9] | 99.0% [98.5, 99.3] |
| guards_off:0.84 @ 0.84 | 99.8% | 43.7% | 99.8% | 56.3% [54.8, 57.9] | 99.7% [99.4, 99.8] |

Guard ablation at 0.98 (test): guards corrected 4 pairs and broke 6; McNemar p = 0.754.
