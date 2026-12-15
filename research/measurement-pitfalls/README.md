# Measuring semantic caches without fooling yourself

Support material for the planned technical report:

> **Measuring Semantic Caches Without Fooling Yourself: Lessons from an LLM Gateway**

**Status:** technical-report support material, not a peer-reviewed paper. Measured
numbers come from the committed final4 EKS run (`final4-20261130T143555Z`, artifacts
at commit `476828d`); deployment metadata rows are marked `documented`. This folder
is additive: no existing source, docs, result, or config file was modified.

---

## Why this exists

The report's argument is that the measured benefit of a semantic cache depends on
accounting choices that are rarely stated. That argument only works if every number
in the prose, tables, and figures can be traced to an artifact. This folder builds
that trace.

- `numbers_ledger.csv` — one row per number that may enter the report.
- `ledger_report.md` — automated checks, plus discrepancies found while building it.
- `figures/` — eight dependency-free SVG figures generated from the same artifacts.
- `build_ledger.py` — regenerates the ledger and checks.
- `figures.py` — regenerates the figures and `figures/manifest.json`.

## Regenerate

No virtualenv or third-party package is required.

```bash
python3 research/measurement-pitfalls/build_ledger.py
python3 research/measurement-pitfalls/figures.py
```

Both scripts read only:

- `bench/results/eks/eks_phases.json`
- `bench/results/eks/budget_{250,500,1000}/eks_phases.json`
- `bench/results/calibration.json`
- `bench/results/eks/cpu_probe.json`

## Ledger rules

1. No number enters prose, a table, or a figure without a ledger row.
2. `value` is raw; `display` is rounded. Never edit the raw value to match the display.
3. Derived rows carry both `derivation` and `crosscheck`.
4. `status=withdrawn` rows stay in the ledger but never appear in the report.
5. The same nominal condition with different results gets two rows, not an average.
6. Tables and figures read from artifacts or the ledger, never hand-typed values.
7. Every caption states `n`, share, budget, and single-pass vs 3-rep.

### Columns

| column | purpose |
|---|---|
| `id` | Stable row ID (`ABS-01`, `R4-07`, ...) |
| `section` | Ledger section (`CFG`, `ABS`, `R1`–`R7`, `TAB`) |
| `location` | Planned location (`Abstract`, `§5.2`, `Table 5`, `Figure 4`) |
| `claim` | Short sentence the number supports |
| `metric` | `hit_rate`, `precision`, `skip_rate`, `wall_s`, ... |
| `value` | Raw value, full precision |
| `display` | Rounded string used in prose |
| `unit` | `%`, `ms`, `s`, `count`, ... |
| `n_num`, `n_den` | Numerator and denominator when applicable |
| `uncertainty` | Single-pass caveat, Wilson interval, or 3-rep range |
| `artifact` | Path under `bench/results/` |
| `selector` | Arm/class/share/budget filter |
| `field` | JSON key or computed field |
| `derivation` | Formula for derived rows |
| `crosscheck` | Independent path or arithmetic used to verify |
| `status` | `verified`, `derived`, `documented`, `todo`, `schematic` |
| `notes` | Caveats |

## What the ledger already caught

These are the reasons to write against the ledger instead of the existing prose.

1. **The 80% exact-only gap is +5.5 points, not +5.6.** Raw counts are
   `710/800` (semantic) vs `666/800` (exact), so the gap is `44/800 = 5.5`.
   The published `+5.6` subtracts the rounded percentages `88.8 - 83.2`.
2. **The full gap is `+9.8 / +8.9 / +5.5`, not `+9.8 / +8.8 / +5.6`.**
   Raw gaps are `78/800`, `71/800`, and `44/800`. The middle value `8.875`
   rounds to `8.9`, not `8.8`.
3. **"91–94% of hits are exact/alias" is slightly narrow.** Raw shares are
   `90.6%` (50% share), `91.4%` (20% share), and `94.1%` (80% share). Use
   `90.6–94.1%`, or say `91–94%` only as a deliberate rounding.
4. **The `64` vs `31` skip pair is variance, not a replicate.** Both are
   `20%` share at `500 ms`, but from separate runs; wall times are `10.59 s`
   and `8.97 s`. Keep both and label the pair "same nominal condition."
5. **The repeat-class lift is real but its mechanism is unresolved.** final4
   JSONL has no `inflight_at_dispatch` field, so the report cannot yet separate
   rewording from storage lag. `R1-10` is a `todo`, not a claim.

## Figures

All figures are generated from artifacts, not hand-drawn. `figures/manifest.json`
carries the captions and source list.

| figure | file | message |
|---|---|---|
| 1 | `figures/fig1_accounting.svg` | Pooled repeats report 44–78% against 18–31% for first-sight prompts |
| 2 | `figures/fig2_exact_vs_semantic.svg` | Semantic adds +9.8 / +8.9 / +5.5 points; single-pass noise is ~4 points |
| 3 | `figures/fig3_hit_decomposition.svg` | Most hits are prewarmed exact; semantic hits are a thin slice |
| 4 | `figures/fig4_precision.svg` | Pooled precision hides first-sight errors; Wilson intervals and counts |
| 5 | `figures/fig5_budget.svg` | Budget skips in the share sweep and the budget sweep; the 64-vs-31 pair |
| 6 | `figures/fig6_upstream_latency.svg` | Wall and latency benefit grow with upstream TTFT; conditional result |
| 7 | `figures/fig7_flush_timeline.svg` | Flush validity is a protocol property; schematic, no invented counts |
| 8 | `figures/fig8_wall_vs_latency.svg` | Wall/requests (33.8 ms) vs measured mean e2e (834.1 ms) |

Figure 7 deliberately omits numeric stale-write counts. final4 has no artifact
recording the intermediate `2 / 1 / 0` numbers that appeared in earlier planning,
so the figure stays schematic rather than presenting unverifiable data.

## Planned section mapping

| report section | ledger sections | figures |
|---|---|---|
| Introduction | `CFG` | — |
| Related work | — | — |
| System and setup | `CFG` | — |
| Measurement protocol | `R5` | 7 |
| Results: accounting | `R1`, `ABS` | 1 |
| Results: exact-only control | `R2` | 2, 3 |
| Results: precision attribution | `R3` | 4 |
| Results: bounded lookup | `R4` | 5 |
| Results: flush validity | `R5` | 7 |
| Results: clocks | `R6` | 8 |
| Results: upstream latency | `R7` | 6 |
| Threats to validity | `CFG`, notes | — |

## Scope and limitations

- One gateway implementation, one embedder (`bge-small`), one cluster, one mock
  upstream. The report must say this in the abstract.
- Main corpus: 40 adversarial groups, 120 first-sight paraphrases. Holdout:
  15 groups, 45 paraphrases. The deployed EKS arms use the 40-group corpus.
- Share-sweep and budget-sweep points are single pass. Only the suite arms are
  3-rep medians. Treat single-pass differences below ~4 points as unresolved.
- No GPTCache, MeanCache, vCache, or LiteLLM baselines yet. The technical report
  positions against them; it does not claim to outperform them.
- The vCache external-validity check is optional and post-GATE. It is not part of
  this ledger.

## What not to do with this folder

- Do not present it as peer-reviewed research.
- Do not call the gateway a novel cache.
- Do not copy a `display` value into prose when the row's `value` disagrees with it.
- Do not average the `64` and `31` skip counts.
- Do not use the withdrawn pre-fix runs referenced by `docs/RESULTS.md`; the
  quarantine directory named there is not present in this checkout, so the
  pre-fix numbers cannot be re-derived here.
