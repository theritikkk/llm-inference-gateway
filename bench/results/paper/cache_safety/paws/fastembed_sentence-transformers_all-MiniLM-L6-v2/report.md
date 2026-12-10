# Cache safety: paws / `fastembed:sentence-transformers/all-MiniLM-L6-v2`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.619 / 0.617.
Chosen on dev: guards on {'best_f05': 0.98, 'safe': None}, guards off {'best_f05': 0.98, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.98 | 50.7% | 52.2% | 60.7% | 47.8% [45.6, 50.0] | 43.0% [40.9, 45.0] |
| guards_off:best_f05 @ 0.98 | 50.9% | 52.3% | 61.0% | 47.7% [45.6, 49.9] | 43.1% [41.1, 45.2] |
| guards_on:0.84 @ 0.84 | 97.0% | 43.9% | 97.5% | 56.1% [54.6, 57.7] | 96.5% [95.7, 97.2] |
| guards_off:0.84 @ 0.84 | 97.7% | 43.9% | 98.2% | 56.1% [54.6, 57.7] | 97.3% [96.5, 97.8] |

Guard ablation at 0.98 (test): guards corrected 4 pairs and broke 6; McNemar p = 0.754.
