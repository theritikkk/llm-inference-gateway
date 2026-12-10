# Semantic cache threshold sweep

40 canonical prompts form the index; 120 paraphrases plus the 40 canonicals are replayed through a top-3 lookup that applies the numeric, negation, and antonym guards.

Embedder: `fastembed:BAAI/bge-small-en-v1.5:384:v1`

## Threshold table

| threshold | correct hits | wrong hits | misses | guard-blocked | paraphrase recall | precision |
|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 116 | 2 | 42 | 1 | 63.3% | 98.3% |
| 0.81 | 112 | 2 | 46 | 1 | 60.0% | 98.2% |
| 0.82 | 97 | 2 | 61 | 1 | 47.5% | 98.0% |
| 0.83 | 88 | 2 | 70 | 1 | 40.0% | 97.8% |
| 0.84 | 84 | 1 | 75 | 0 | 36.7% | 98.8% |
| 0.85 | 75 | 1 | 84 | 0 | 29.2% | 98.7% |
| 0.86 | 67 | 1 | 92 | 0 | 22.5% | 98.5% |
| 0.87 | 62 | 1 | 97 | 0 | 18.3% | 98.4% |
| 0.88 | 53 | 1 | 106 | 0 | 10.8% | 98.2% |
| 0.89 | 52 | 1 | 107 | 0 | 10.0% | 98.1% |
| 0.90 | 50 | 1 | 109 | 0 | 8.3% | 98.0% |
| 0.91 **recommended** | 47 | 0 | 113 | 0 | 5.8% | 100.0% |
| 0.92 | 46 | 0 | 114 | 0 | 5.0% | 100.0% |
| 0.93 | 43 | 0 | 117 | 0 | 2.5% | 100.0% |
| 0.94 | 43 | 0 | 117 | 0 | 2.5% | 100.0% |
| 0.95 | 42 | 0 | 118 | 0 | 1.7% | 100.0% |
| 0.96 | 41 | 0 | 119 | 0 | 0.8% | 100.0% |
| 0.97 | 41 | 0 | 119 | 0 | 0.8% | 100.0% |
| 0.98 | 40 | 0 | 120 | 0 | 0.0% | 100.0% |

## Why the guards exist

| group | hard negative | max cross-sim | passed guard | own paraphrase p50 |
|---|---|---:|---:|---:|
| g02 | g01 | 0.8351 | 3/3 | 0.8404 |
| g04 | g03 | 0.8311 | 0/3 | 0.7930 |
| g06 | g05 | 0.7530 | 0/3 | 0.8583 |
| g08 | g07 | 0.7630 | 2/3 | 0.8416 |
| g10 | g09 | 0.8014 | 3/3 | 0.8828 |
| g12 | g11 | 0.8940 | 0/3 | 0.9174 |
| g14 | g13 | 0.8060 | 3/3 | 0.8338 |
| g16 | g15 | 0.7463 | 2/3 | 0.7360 |
| g18 | g17 | 0.7021 | 3/3 | 0.8156 |
| g20 | g19 | 0.7122 | 3/3 | 0.8567 |
| g22 | g21 | 0.6883 | 3/3 | 0.7884 |
| g24 | g23 | 0.6271 | 0/3 | 0.8532 |
| g29 | g28 | 0.7166 | 3/3 | 0.8261 |
| g34 | g33 | 0.7012 | 3/3 | 0.8165 |
| g36 | g35 | 0.7945 | 0/3 | 0.8131 |

At the recommended threshold of **0.91**, the simulated cache serves 47/160 prompts correctly, 0 incorrectly, and saves 47 upstream calls.

