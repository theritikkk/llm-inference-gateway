# Cache safety: qqp / `fastembed:BAAI/bge-base-en-v1.5`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.864 / 0.809.
Chosen on dev: guards on {'best_f05': 0.89, 'safe': None}, guards off {'best_f05': 0.89, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.89 | 29.6% | 73.3% | 59.0% | 26.7% [24.3, 29.3] | 12.5% [11.3, 13.9] |
| guards_off:best_f05 @ 0.89 | 31.9% | 72.0% | 62.3% | 28.0% [25.6, 30.6] | 14.1% [12.8, 15.5] |
| guards_on:0.84 @ 0.84 | 44.2% | 64.6% | 77.5% | 35.4% [33.2, 37.6] | 24.7% [23.1, 26.5] |
| guards_off:0.84 @ 0.84 | 48.7% | 63.7% | 84.2% | 36.3% [34.2, 38.5] | 28.0% [26.3, 29.8] |

Guard ablation at 0.89 (test): guards corrected 40 pairs and broke 48; McNemar p = 0.456.
