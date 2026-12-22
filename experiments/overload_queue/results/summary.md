## after / burst_q200 (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 700 | 100 | - | 10.94/21.24/21.24 | 0.99/1.10/1.10 |

Backend work after the client left (per run): slot-seconds 3.77, 16.94, 3.81; requests started after the client left 0, 0, 0; tokens 0, 122, 0.
Sender: max send lateness 0.0902, 0.0817, 0.1171 s; max event-loop lag 0.09, 0.075, 0.094 s; connection errors 0, 0, 0.

## after / burst_unlimited (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 0 | 800 | - | 10.95/21.22/21.22 | -/-/- |

Backend work after the client left (per run): slot-seconds 7.24, 7.39, 7.04; requests started after the client left 0, 1, 0; tokens 0, 0, 0.
Sender: max send lateness 0.0849, 0.0873, 0.0857 s; max event-loop lag 0.09, 0.082, 0.082 s; connection errors 0, 0, 0.

## after / steady (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.15/10.18/10.19 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 11.16/12.05/12.10 | -/-/- |
| p2_20rps | 2400 | 343-360 | 0-1 | 2040-2056 | 2.86-3.001 | 21.00/29.13/29.87 | 25.01/25.01/25.01 |
| p3_100rps | 12000 | 0-301 | 3-4240 | 7459-11997 | 0-2.509 | 19.31/28.67/28.79 | 29.01/29.02/29.02 |
| p4_5rps | 600 | 551 | 0 | 49 | 4.599 | 10.15/24.73/28.91 | -/-/- |

Backend work after the client left (per run): slot-seconds 281.48, 713.47, 630.37; requests started after the client left 0, 0, 0; tokens 3029, 7803, 6922.
Recovery after 10x (s, per run): 49.81, 49.81, 49.81.
Sender: max send lateness 0.0705, 0.0648, 0.0638 s; max event-loop lag 0.093, 0.11, 0.104 s; connection errors 0, 0, 0.

## after / steady_q200 (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.14/10.17/10.18 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 11.10/12.12/12.17 | -/-/- |
| p2_20rps | 2400 | 688-714 | 1022-1025 | 664-687 | 5.736-5.952 | 29.90/29.99/30.00 | 0.01/0.02/0.03 |
| p3_100rps | 12000 | 180-264 | 10798-10800 | 938-1020 | 1.5-2.2 | 29.98/30.00/30.00 | 0.00/0.01/0.04 |
| p4_5rps | 600 | 599 | 1 | 0 | 5 | 10.15/27.18/29.45 | 0.00/0.00/0.00 |

Backend work after the client left (per run): slot-seconds 5.06, 4.53, 4.0; requests started after the client left 0, 0, 0; tokens 8, 5, 1.
Recovery after 10x (s, per run): 40.21, 40.01, 40.21.
Sender: max send lateness 0.0244, 0.0212, 0.0171 s; max event-loop lag 0.109, 0.108, 0.089 s; connection errors 0, 0, 0.

## after_nocancel / burst_unlimited (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 0 | 800 | - | 10.96/21.23/21.24 | -/-/- |

Backend work after the client left (per run): slot-seconds 62.92, 70.55, 66.08; requests started after the client left 429, 491, 465; tokens 429, 491, 465.
Sender: max send lateness 0.0876, 0.0814, 0.1046 s; max event-loop lag 0.088, 0.073, 0.079 s; connection errors 0, 0, 0.

## after_nocancel / steady (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.14/10.17/10.18 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 11.13/12.11/12.16 | -/-/- |
| p2_20rps | 2400 | 338-348 | 0 | 2052-2062 | 2.818-2.901 | 20.95/29.14/29.81 | -/-/- |
| p3_100rps | 12000 | 1-301 | 3495-4376 | 7323-8504 | 0.008-2.509 | 19.31/28.50/28.52 | 8.28/26.98/28.68 |
| p4_5rps | 600 | 550-557 | 0-43 | 0-49 | 4.591-4.649 | 10.15/24.72/28.87 | 6.05/6.05/6.05 |

Backend work after the client left (per run): slot-seconds 165.52, 261.36, 430.33; requests started after the client left 0, 0, 0; tokens 1855, 2967, 4874.
Recovery after 10x (s, per run): 49.81, 40.21, 8.61.
Sender: max send lateness 0.0626, 0.0597, 0.0516 s; max event-loop lag 0.108, 0.099, 0.103 s; connection errors 0, 0, 0.

## baseline / burst_unlimited (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 0 | 800 | - | 10.91/21.24/21.26 | -/-/- |

Backend work after the client left (per run): slot-seconds 48.19, 44.41, 50.12; requests started after the client left 428, 387, 432; tokens 428, 387, 432.
Sender: max send lateness 0.0836, 0.1044, 0.1072 s; max event-loop lag 0.088, 0.084, 0.091 s; connection errors 0, 0, 0.

## baseline / steady (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.11/10.15/10.18 | -/-/- |
| p1_10rps | 1200 | 1189-1200 | 0 | 0-11 | 9.917-10.008 | 10.82/11.42/11.48 | -/-/- |
| p2_20rps | 2400 | 249-438 | 0-2 | 1962-2149 | 2.076-3.652 | 20.68/28.99/29.83 | 25.71/25.71/25.71 |
| p3_100rps | 12000 | 795-879 | 6-29 | 11092-11199 | 6.626-7.326 | 10.31/10.62/10.85 | 29.72/29.86/29.86 |
| p4_5rps | 600 | 555-556 | 0-1 | 44-45 | 4.633-4.641 | 10.15/24.47/28.82 | 23.68/23.68/23.68 |

Backend work after the client left (per run): slot-seconds 311.29, 354.66, 259.02; requests started after the client left 378, 335, 202; tokens 3137, 3561, 2693.
Recovery after 10x (s, per run): 47.81, 40.01, 40.01.
Sender: max send lateness 0.8654, 0.4059, 0.0671 s; max event-loop lag 1.055, 0.298, 0.111 s; connection errors 0, 0, 0.

## round2 / burst_unlimited (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 0 | 800 | - | 10.99/21.19/21.19 | -/-/- |

Backend work after the client left (per run): slot-seconds 10.51, 37.69, 10.34; requests started after the client left 0, 0, 1; tokens 26, 301, 16.
Sender: max send lateness 0.0838, 0.0877, 0.0861 s; max event-loop lag 0.078, 0.085, 0.085 s; connection errors 0, 0, 0.

## round2 / burst_wait15 (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 400 | 400 | - | 10.93/21.17/21.17 | 1.04/1.12/1.13 |

Backend work after the client left (per run): slot-seconds 5.52, 7.57, 5.51; requests started after the client left 0, 0, 0; tokens 0, 0, 0.
Sender: max send lateness 0.0816, 0.0931, 0.1005 s; max event-loop lag 0.078, 0.069, 0.07 s; connection errors 0, 0, 0.

## round2 / burst_wait15_hint10 (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 800 | 0 | - | 10.96/21.17/21.17 | 0.92/1.11/1.16 |

Backend work after the client left (per run): slot-seconds 0.0, 0.0, 0.0; requests started after the client left 0, 0, 0; tokens 0, 0, 0.
Sender: max send lateness 0.0965, 0.0878, 0.0922 s; max event-loop lag 0.086, 0.087, 0.086 s; connection errors 0, 0, 0.

## round2 / steady (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.14/10.17/10.18 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 11.15/12.13/12.17 | -/-/- |
| p2_20rps | 2400 | 544-801 | 608-625 | 974-1248 | 4.535-6.678 | 25.07/29.96/29.99 | 0.01/0.02/0.04 |
| p3_100rps | 12000 | 427-487 | 7052-7109 | 4404-4521 | 3.559-4.059 | 21.11/29.95/29.97 | 0.00/0.01/0.14 |
| p4_5rps | 600 | 563-565 | 35-37 | 0 | 4.699-4.716 | 10.15/22.42/26.80 | 0.01/0.02/0.03 |

Backend work after the client left (per run): slot-seconds 38.8, 35.01, 43.95; requests started after the client left 0, 0, 0; tokens 439, 383, 503.
Recovery after 10x (s, per run): 35.41, 35.61, 35.21.
Sender: max send lateness 0.0487, 0.0669, 0.0395 s; max event-loop lag 0.103, 0.105, 0.111 s; connection errors 0, 0, 0.

## round2 / steady_wait15 (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.11/10.17/10.18 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 10.75/11.40/11.45 | -/-/- |
| p2_20rps | 2400 | 1307-1324 | 1076-1093 | 0 | 10.896-11.038 | 25.13/25.24/25.27 | 0.01/0.02/0.03 |
| p3_100rps | 12000 | 1179-1181 | 10819-10821 | 0 | 9.826-9.842 | 25.18/25.25/25.27 | 0.00/0.02/0.04 |
| p4_5rps | 600 | 599 | 1 | 0 | 5 | 10.15/22.27/24.52 | 0.00/0.00/0.00 |

Backend work after the client left (per run): slot-seconds 0.0, 0.0, 0.0; requests started after the client left 0, 0, 0; tokens 0, 0, 0.
Recovery after 10x (s, per run): 30.21, 30.01, 30.41.
Sender: max send lateness 0.0258, 0.0641, 0.0177 s; max event-loop lag 0.105, 0.118, 0.092 s; connection errors 0, 0, 0.

## round3 / burst_unlimited (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| burst | 1000 | 200 | 0 | 800 | - | 10.89/21.11/21.11 | -/-/- |

Backend work after the client left (per run): slot-seconds 22.91, 7.26, 34.11; requests started after the client left 1, 1, 1; tokens 159, 0, 275.
Sender: max send lateness 0.0922, 0.1082, 0.0928 s; max event-loop lag 0.101, 0.091, 0.075 s; connection errors 0, 0, 0.

## round3 / steady (3 runs)

| phase | requests | ok within 30 s | refused | client gave up | goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |
|---|---|---|---|---|---|---|---|
| p0_5rps | 600 | 600 | 0 | 0 | 5.008 | 10.14/10.17/10.18 | -/-/- |
| p1_10rps | 1200 | 1200 | 0 | 0 | 10.008 | 11.19/12.14/12.21 | -/-/- |
| p2_20rps | 2400 | 1072-1135 | 1041-1045 | 220-283 | 8.937-9.462 | 29.91/29.99/30.00 | 0.01/0.02/0.03 |
| p3_100rps | 12000 | 623-747 | 10811-10818 | 435-563 | 5.192-6.226 | 29.95/30.00/30.00 | 0.00/0.01/0.05 |
| p4_5rps | 600 | 599 | 1 | 0 | 5 | 10.16/27.02/29.39 | 0.01/0.01/0.01 |

Backend work after the client left (per run): slot-seconds 1.28, 1.31, 1.16; requests started after the client left 0, 0, 0; tokens 0, 0, 0.
Recovery after 10x (s, per run): 40.41, 40.01, 39.81.
Sender: max send lateness 0.0252, 0.0214, 0.0311 s; max event-loop lag 0.114, 0.101, 0.1 s; connection errors 0, 0, 0.
