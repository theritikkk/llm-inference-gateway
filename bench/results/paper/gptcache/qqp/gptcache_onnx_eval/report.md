# Cache safety: qqp / `gptcache_onnx_eval`

Pairs: dev 1000, test 1000. AUROC (test, guards off / on): 0.974 / 0.974.
Chosen on dev: guards on {'best_f05': 0.76, 'safe': None}, guards off {'best_f05': 0.76, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.76 | 37.5% | 90.1% | 88.7% | 9.9% [7.2, 13.3] | 6.0% [4.4, 8.1] |
| guards_off:best_f05 @ 0.76 | 37.5% | 90.1% | 88.7% | 9.9% [7.2, 13.3] | 6.0% [4.4, 8.1] |
| guards_on:0.84 @ 0.84 | 36.0% | 91.1% | 86.1% | 8.9% [6.4, 12.3] | 5.2% [3.7, 7.2] |
| guards_off:0.84 @ 0.84 | 36.0% | 91.1% | 86.1% | 8.9% [6.4, 12.3] | 5.2% [3.7, 7.2] |

Guard ablation at 0.76 (test): guards corrected 0 pairs and broke 0; McNemar p = 1.

At GPTCache's default threshold 0.8 (test): hit rate 36.8%, precision 90.5%, recall 87.4%, false-hit rate 9.5% [6.9%, 12.9%].
