# Cache safety: paws / `ollama:nomic-embed-text`

Pairs: dev 4000, test 4000. AUROC (test, guards off / on): 0.659 / 0.658.
Chosen on dev: guards on {'best_f05': 0.98, 'safe': None}, guards off {'best_f05': 0.98, 'safe': None}.

| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |
|---|---:|---:|---:|---:|---:|
| guards_on:best_f05 @ 0.98 | 67.1% | 50.6% | 77.9% | 49.4% [47.5, 51.3] | 58.8% [56.8, 60.8] |
| guards_off:best_f05 @ 0.98 | 67.4% | 50.6% | 78.2% | 49.4% [47.5, 51.3] | 59.0% [57.0, 61.0] |
| guards_on:0.84 @ 0.84 | 99.1% | 43.6% | 99.1% | 56.4% [54.8, 57.9] | 99.1% [98.6, 99.4] |
| guards_off:0.84 @ 0.84 | 99.8% | 43.6% | 99.8% | 56.4% [54.8, 57.9] | 99.8% [99.5, 99.9] |

Guard ablation at 0.98 (test): guards corrected 5 pairs and broke 5; McNemar p = 1.
