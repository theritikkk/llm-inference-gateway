# Cache safety: qqp / `fastembed:BAAI/bge-small-en-v1.5`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.863 / 0.808.
Chosen on dev: guards on {'best_f05': 0.91, 'safe': None}, guards off {'best_f05': 0.91, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.91 | 28.9% | 73.6% | 57.8% | 26.4% [23.9, 29.0] | 12.1% [10.9, 13.4] |
| guards_off:best_f05 @ 0.91 | 30.8% | 72.5% | 60.6% | 27.5% [25.1, 30.1] | 13.4% [12.1, 14.8] |
| guards_on:0.84 @ 0.84 | 49.9% | 61.0% | 82.6% | 39.0% [36.9, 41.2] | 30.8% [29.1, 32.7] |
| guards_off:0.84 @ 0.84 | 55.8% | 59.9% | 90.7% | 40.1% [38.1, 42.1] | 35.4% [33.5, 37.3] |

Guard ablation at 0.91 (test): guards corrected 34 pairs and broke 41; McNemar p = 0.488.
