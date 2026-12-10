# Cache safety: qqp / `ollama:nomic-embed-text`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.863 / 0.808.
Chosen on dev: guards on {'best_f05': 0.89, 'safe': None}, guards off {'best_f05': 0.89, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.89 | 30.2% | 72.8% | 59.7% | 27.2% [24.7, 29.7] | 13.0% [11.7, 14.3] |
| guards_off:best_f05 @ 0.89 | 32.4% | 71.8% | 63.1% | 28.2% [25.9, 30.8] | 14.5% [13.2, 15.9] |
| guards_on:0.84 @ 0.84 | 43.2% | 65.3% | 76.7% | 34.7% [32.5, 37.0] | 23.7% [22.1, 25.4] |
| guards_off:0.84 @ 0.84 | 47.9% | 64.2% | 83.4% | 35.8% [33.7, 38.0] | 27.1% [25.4, 28.9] |

Guard ablation at 0.89 (test): guards corrected 38 pairs and broke 50; McNemar p = 0.241.
