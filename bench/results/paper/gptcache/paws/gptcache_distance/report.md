# Cache safety: paws / `gptcache_distance`

Pairs: dev 1000, test 1000. AUROC (test, guards off / on): 0.615 / 0.615.
Chosen on dev: guards on {'best_f05': 0.98, 'safe': None}, guards off {'best_f05': 0.98, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.98 | 66.9% | 47.4% | 74.9% | 52.6% [48.8, 56.4] | 61.0% [57.0, 64.9] |
| guards_off:best_f05 @ 0.98 | 66.9% | 47.4% | 74.9% | 52.6% [48.8, 56.4] | 61.0% [57.0, 64.9] |
| guards_on:0.84 @ 0.84 | 100.0% | 42.3% | 100.0% | 57.7% [54.6, 60.7] | 100.0% [99.3, 100.0] |
| guards_off:0.84 @ 0.84 | 100.0% | 42.3% | 100.0% | 57.7% [54.6, 60.7] | 100.0% [99.3, 100.0] |

Guard ablation at 0.98 (test): guards corrected 0 pairs and broke 0; McNemar p = 1.

At GPTCache's default threshold 0.8 (test): hit rate 100.0%, precision 42.3%, recall 100.0%, false-hit rate 57.7% [54.6%, 60.7%].
