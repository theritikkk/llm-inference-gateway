# Cache safety: paws / `fastembed:BAAI/bge-base-en-v1.5`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.614 / 0.613.
Chosen on dev: guards on {'best_f05': 0.98, 'safe': None}, guards off {'best_f05': 0.98, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.98 | 56.5% | 50.4% | 65.4% | 49.6% [47.5, 51.6] | 49.7% [47.7, 51.8] |
| guards_off:best_f05 @ 0.98 | 56.8% | 50.4% | 65.6% | 49.6% [47.5, 51.6] | 49.9% [47.9, 52.0] |
| guards_on:0.84 @ 0.84 | 98.8% | 43.6% | 98.7% | 56.4% [54.9, 57.9] | 98.8% [98.3, 99.2] |
| guards_off:0.84 @ 0.84 | 99.5% | 43.6% | 99.4% | 56.4% [54.9, 57.9] | 99.6% [99.2, 99.8] |

Guard ablation at 0.98 (test): guards corrected 5 pairs and broke 4; McNemar p = 1.
