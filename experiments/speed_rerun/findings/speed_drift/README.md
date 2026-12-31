# The Mac's speed drifts between days (found 2026-12-30)

Same model, settings, seed, macOS 27.3.1, Ollama 0.40.26, Low Power Mode off, on AC.

## qwen2.5:7b, 256 tokens, 4 at once, no-cache phase (completion tokens / wall)
| run | when (UTC) | tok/s | wall s |
|---|---|---|---|
| os_check (the "macOS check") | 2026-12-24/25 | 40.2 | |
| stage-1 reps 1-5 (re-run after the check) | 2026-12-25 10:33-14:30 | 31.2-31.6 | rep 1: 1,183 |
| drift check, rep-1 seed (`models_driftcheck_20261230`) | 2026-12-30 ~21:55 local | 40.4 | 909 |
| old-macOS reps 1-5 (27.2.1) | before 2026-12-25 | 29.5-31.5 | |

falcon3:7b shows the same: Dec 26 runs 1,193-1,264 s (no-cache wall), Dec 29-30 runs 1,007-1,122 s.

## What this means
- The drift is the whole Mac, not one model: ~28 % for qwen2.5:7b, ~10-15 % for falcon3:7b.
- **The macOS-update verdict was probably wrong.** The check run (40.2 tok/s) was fast and the five
  repeats after it on the same new macOS were slow again (31.2-31.6), like the old-macOS ones. So the
  "different" verdict came from this fast/slow state, not from macOS 27.3.1; the stage-1 re-run was
  not needed (it did no harm: both sets are kept).
- The cause is not known. machine.log (snapshots at each model start) shows nothing that clearly
  differs (MySQL runs in both periods). Not tested: thermals over long sequences, background indexing.
- For the paper: numbers inside one session compare fairly (that is why the on/off tests alternate on
  one day). Absolute tok/s for the stage-1 runs (Dec 24-28) can be ~10-28 % lower than the same Mac
  in its fast state. Report that, or re-measure a few models in one session.
