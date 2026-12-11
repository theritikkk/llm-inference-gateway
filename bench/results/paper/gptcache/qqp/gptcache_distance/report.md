# Cache safety: qqp / `gptcache_distance`

Pairs: dev 1000, test 1000. AUROC (test, guards off / on): 0.884 / 0.884.
Chosen on dev: guards on {'best_f05': 0.88, 'safe': None}, guards off {'best_f05': 0.88, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.88 | 48.9% | 68.3% | 87.7% | 31.7% [27.7, 36.0] | 25.0% [21.8, 28.6] |
| guards_off:best_f05 @ 0.88 | 48.9% | 68.3% | 87.7% | 31.7% [27.7, 36.0] | 25.0% [21.8, 28.6] |
| guards_on:0.84 @ 0.84 | 60.5% | 61.2% | 97.1% | 38.8% [35.0, 42.8] | 38.0% [34.2, 41.9] |
| guards_off:0.84 @ 0.84 | 60.5% | 61.2% | 97.1% | 38.8% [35.0, 42.8] | 38.0% [34.2, 41.9] |

Guard ablation at 0.88 (test): guards corrected 0 pairs and broke 0; McNemar p = 1.

At GPTCache's default threshold 0.8 (test): hit rate 69.6%, precision 54.6%, recall 99.7%, false-hit rate 45.4% [41.7%, 49.1%].
