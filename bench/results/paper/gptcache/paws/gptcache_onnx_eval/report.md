# Cache safety: paws / `gptcache_onnx_eval`

Pairs: dev 1000, test 1000. AUROC (test, guards off / on): 0.530 / 0.530.
Chosen on dev: guards on {'best_f05': 0.7, 'safe': None}, guards off {'best_f05': 0.7, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.7 | 89.2% | 42.6% | 89.8% | 57.4% [54.1, 60.6] | 88.7% [85.9, 91.1] |
| guards_off:best_f05 @ 0.7 | 89.2% | 42.6% | 89.8% | 57.4% [54.1, 60.6] | 88.7% [85.9, 91.1] |
| guards_on:0.84 @ 0.84 | 82.9% | 43.7% | 85.6% | 56.3% [52.9, 59.7] | 80.9% [77.5, 83.9] |
| guards_off:0.84 @ 0.84 | 82.9% | 43.7% | 85.6% | 56.3% [52.9, 59.7] | 80.9% [77.5, 83.9] |

Guard ablation at 0.7 (test): guards corrected 0 pairs and broke 0; McNemar p = 1.

At GPTCache's default threshold 0.8 (test): hit rate 86.4%, precision 42.8%, recall 87.5%, false-hit rate 57.2% [53.9%, 60.4%].
