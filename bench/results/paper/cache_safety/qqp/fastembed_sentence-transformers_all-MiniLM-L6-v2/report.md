# Cache safety: qqp / `fastembed:sentence-transformers/all-MiniLM-L6-v2`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.857 / 0.805.
Chosen on dev: guards on {'best_f05': 0.88, 'safe': None}, guards off {'best_f05': 0.88, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.88 | 23.9% | 76.2% | 49.6% | 23.8% [21.2, 26.6] | 9.0% [8.0, 10.2] |
| guards_off:best_f05 @ 0.88 | 25.6% | 74.2% | 51.5% | 25.8% [23.2, 28.6] | 10.4% [9.3, 11.7] |
| guards_on:0.84 @ 0.84 | 31.9% | 70.7% | 61.2% | 29.3% [26.8, 31.8] | 14.8% [13.4, 16.2] |
| guards_off:0.84 @ 0.84 | 34.6% | 69.1% | 65.0% | 30.9% [28.5, 33.3] | 16.9% [15.5, 18.4] |

Guard ablation at 0.88 (test): guards corrected 36 pairs and broke 28; McNemar p = 0.382.
