# Benchmark leaderboard

Sorted by: unsafe auto-registrations (lower is better), then routing accuracy, field accuracy, cost.
Variants averaged: clean, lowres, skew

| System | Unsafe auto | Routing acc. | Field acc. | Docs exact | Auto rate | HW recall | HW false alarms | USD / invoice | Calls / inv. | p50 s |
|---|---|---|---|---|---|---|---|---|---|---|
| deepseek-v4.1-flash | 0 | 75.0% | 98.38% | 72.2% | 44% | 0% | 0 | 0.00000* | 1.00 | 7.4 |
| pair:deepseek-v4.1-flash+glm-5.3-flash | 0 | 75.0% | 98.38% | 72.2% | 44% | 33% | 0 | 0.00135* | 2.00 | 7.4 |
| cascade:deepseek-v4.1-flash+glm-5.3-flash>minimax-m3 | 0 | 75.0% | 98.38% | 75.0% | 44% | 67% | 0 | 0.00216* | 2.39 | 7.4 |
| cascade:deepseek-v4.1-flash+minimax-m3>glm-5.3-flash | 0 | 75.0% | 98.38% | 75.0% | 44% | 100% | 0 | 0.00315* | 2.50 | 7.4 |
| cascade:glm-5.3-flash+deepseek-v4.1-flash>minimax-m3 | 0 | 75.0% | 98.23% | 80.6% | 44% | 67% | 0 | 0.00216* | 2.39 | 7.4 |
| cascade:glm-5.3-flash+minimax-m3>deepseek-v4.1-flash | 0 | 75.0% | 98.23% | 80.6% | 44% | 100% | 0 | 0.00399* | 2.56 | 6.5 |
| cascade:minimax-m3+deepseek-v4.1-flash>glm-5.3-flash | 0 | 75.0% | 95.37% | 61.1% | 44% | 100% | 0 | 0.00315* | 2.50 | 7.4 |
| cascade:minimax-m3+glm-5.3-flash>deepseek-v4.1-flash | 0 | 75.0% | 95.29% | 61.1% | 44% | 100% | 0 | 0.00399* | 2.56 | 6.5 |
| glm-5.3-flash | 0 | 69.4% | 97.84% | 77.8% | 39% | 33% | 0 | 0.00135 | 1.00 | 4.1 |
| pair:deepseek-v4.1-flash+minimax-m3 | 0 | 69.4% | 98.38% | 72.2% | 39% | 100% | 0 | 0.00264* | 2.00 | 7.4 |
| pair:glm-5.3-flash+minimax-m3 | 0 | 69.4% | 97.84% | 77.8% | 39% | 100% | 0 | 0.00399 | 2.00 | 4.3 |
| minimax-m3 | 0 | 61.1% | 93.90% | 52.8% | 33% | 100% | 0 | 0.00264 | 1.00 | 3.6 |

\* includes a model whose Litol price is not published; only priced calls are counted.
