# Zipf traffic, s = 0.8 / 1.0 / 1.2

10 minutes per skew, open-model arrivals, against a mock upstream calibrated
to gemma3:4b (TTFT and decode speed).

| s | hit rate (95% CI) | hit TTFT p50 | miss TTFT p50 | upstream calls saved / 1,000 |
|---|---|---:|---:|---:|
| 0.8 | 30.6% (25.6–36.0) | 5.6 ms | 1685 ms | 306 |
| 1.0 | 50.2% (44.6–55.8) | 4.4 ms | 1671 ms | 502 |
| 1.2 | 67.8% (62.3–72.8) | 5.3 ms | 1646 ms | 678 |

Correction: the first summaries counted upstream calls by summing every
`gateway_upstream_requests_total` series, which includes both the `attempt`
and the `success` series and so double-counted each call. No request failed
(`failed_rate` 0), so the true count is exactly half; the summaries were
regenerated with that value, and `scripts/paper_zipf.sh` now counts only
`outcome="attempt"`.
