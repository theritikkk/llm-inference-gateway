# Falcon 3 on Kaggle: empty answers

12800 requests, 0 failed. Card: Tesla T4, 15360 MiB, 580.178.04. Ollama 0.40.26.

Each field: this run (the Mac run).

| Test | 1b | 3b | 7b | 10b |
|---|---|---|---|---|
| 200 questions, no system prompt | 13 of 200 (16 of 200) | 187 of 200 (184 of 200) | 1 of 200 (1 of 200) | 108 of 200 (104 of 200) |
| 200 questions, 'You are concise.' | 1 of 200 (1 of 200) | 13 of 200 (9 of 200) | 19 of 200 (20 of 200) | 109 of 200 (116 of 200) |
| 200 questions, 'You are a helpful assistant.' | 0 of 200 (0 of 200) | 162 of 200 (146 of 200) | 0 of 200 (0 of 200) | 141 of 200 (138 of 200) |
| 200 questions, FIXED, all three | 0 of 600 (0 of 600) | 0 of 600 (0 of 600) | 0 of 600 (0 of 600) | 0 of 600 (0 of 600) |
| normal settings, 10 seeds | 9 of 400 (20 of 400) | 283 of 400 (273 of 400) | 1 of 400 (2 of 400) | 102 of 400 (96 of 400) |
| normal settings, FIXED | 0 of 400 (0 of 400) | 0 of 400 (0 of 400) | 0 of 400 (0 of 400) | 0 of 400 (0 of 400) |
| line break typed by the user | 0 of 120 (0 of 120) | 0 of 120 (0 of 120) | 0 of 120 (0 of 120) | 0 of 120 (0 of 120) |
| ends with: question mark | 2 of 40 (3 of 40) | 32 of 40 (30 of 40) | 0 of 40 (0 of 40) | 8 of 40 (8 of 40) |
| ends with: dot | 2 of 40 (2 of 40) | 37 of 40 (37 of 40) | 0 of 40 (0 of 40) | 12 of 40 (12 of 40) |
| ends with: exclamation mark | 4 of 40 (4 of 40) | 30 of 40 (30 of 40) | 0 of 40 (0 of 40) | 8 of 40 (10 of 40) |
| ends with: colon | 6 of 40 (6 of 40) | 29 of 40 (26 of 40) | 0 of 40 (0 of 40) | 6 of 40 (7 of 40) |
| ends with: nothing | 6 of 40 (8 of 40) | 36 of 40 (34 of 40) | 0 of 40 (0 of 40) | 8 of 40 (8 of 40) |
| ends with: space after | 4 of 40 (5 of 40) | 27 of 40 (23 of 40) | 0 of 40 (0 of 40) | 1 of 40 (1 of 40) |
| ends with: please | 2 of 40 (2 of 40) | 17 of 40 (15 of 40) | 0 of 40 (0 of 40) | 2 of 40 (2 of 40) |
| ends with: line break | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) |
| ends with: two line breaks | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) |
| chat, 1 earlier round | 0 of 30 (0 of 30) | 0 of 30 (0 of 30) | 0 of 30 (0 of 30) | 0 of 30 (0 of 30) |
| chat, 4 earlier rounds | 3 of 30 (3 of 30) | 0 of 30 (0 of 30) | 0 of 30 (0 of 30) | 0 of 30 (0 of 30) |
| chat, FIXED | 0 of 60 (0 of 60) | 0 of 60 (0 of 60) | 0 of 60 (0 of 60) | 0 of 60 (0 of 60) |
| structured answers | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) |
| structured answers, FIXED | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) | 0 of 40 (0 of 40) |
| asked by: shipped | 2 of 40 (2 of 40) | 32 of 40 (30 of 40) | 0 of 40 (0 of 40) | 10 of 40 (9 of 40) |
| asked by: stream | 2 of 40 (2 of 40) | 32 of 40 (30 of 40) | 0 of 40 (0 of 40) | 9 of 40 (9 of 40) |
| asked by: generate | 2 of 40 (2 of 40) | 32 of 40 (30 of 40) | 0 of 40 (0 of 40) | 9 of 40 (9 of 40) |
| asked by: openai | 2 of 40 (2 of 40) | 32 of 40 (30 of 40) | 0 of 40 (0 of 40) | 9 of 40 (9 of 40) |
| four at once | 6 of 120 (9 of 120) | 93 of 120 (90 of 120) | 0 of 120 (0 of 120) | 25 of 120 (27 of 120) |
| full answers | 0 of 20 (1 of 20) | 15 of 20 (15 of 20) | 0 of 20 (0 of 20) | 6 of 20 (5 of 20) |
| full answers, FIXED | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) |
| stop words off | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) |
| stop words off, FIXED | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) | 0 of 20 (0 of 20) |
| begins with the marker: no line break before it | 2 of 80 (6 of 80) | 61 of 80 (60 of 80) | 0 of 80 (0 of 80) | 16 of 80 (18 of 80) |
| begins with the marker: line break before it | 0 of 80 (0 of 80) | 0 of 80 (0 of 80) | 0 of 80 (0 of 80) | 0 of 80 (0 of 80) |

Empty in all: 1749 (Mac: 1713). With the known pattern (4 tokens, then stop): 1691 (Mac: 1659).
With the fixed template: 0 of 4560 empty (Mac: 0 of 4560).
