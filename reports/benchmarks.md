# Batch engine benchmarks

Run on 2026-12-06 with `python -m benchmarks.run`: 12th Gen Intel(R) Core(TM) i7-12650H, 16 logical CPUs, Windows-10-10.0.26300-SP0, Python 3.11.9, NumPy 2.4.6. Single process; NumPy's element-wise functions run on one core.

Random books of fixed-rate bonds (mostly semiannual, up to 30 years; `batch.build.random_book`, seed 2026), processed in chunks of 5,000 bonds sorted by number of cash flows. After one discarded warm-up run, each size is timed 5 times.

## Throughput

Median bonds per second (higher is better), with the coefficient of variation across the repeats.

| Operation | 1,000 bonds | 100,000 bonds | 1,000,000 bonds |
|---|---:|---:|---:|
| Build cash-flow tensors | 35,036 (cv 3.5%) | 122,529 (cv 15.7%) | 142,632 (cv 5.7%) |
| Price from yield | 238,498 (cv 10.8%) | 1,031,789 (cv 10.0%) | 1,183,728 (cv 4.1%) |
| Price + full risk | 112,910 (cv 9.9%) | 599,622 (cv 8.8%) | 664,555 (cv 5.9%) |
| Yield from price | 23,881 (cv 5.6%) | 99,482 (cv 5.3%) | 120,578 (cv 4.6%) |
| Price on curve | 255,513 (cv 3.5%) | 1,400,511 (cv 7.7%) | 1,654,093 (cv 6.1%) |
| Z-spread from price | 17,829 (cv 5.7%) | 77,871 (cv 20.4%) | 97,044 (cv 4.4%) |
| End to end (analyse_book) | 10,412 (cv 5.0%) | 48,032 (cv 11.5%) | 49,573 (cv 4.4%) |

At 1,000,000 bonds, the range over the repeats and the interval for the median (distribution-free; with five runs it is the minimum to the maximum, 94% coverage):

| Operation | Median | Minimum | Maximum | Median seconds |
|---|---:|---:|---:|---:|
| Build cash-flow tensors | 142,632 | 133,834 | 156,078 | 7.01 |
| Price from yield | 1,183,728 | 1,135,174 | 1,248,553 | 0.84 |
| Price + full risk | 664,555 | 635,310 | 740,788 | 1.50 |
| Yield from price | 120,578 | 110,351 | 123,887 | 8.29 |
| Price on curve | 1,654,093 | 1,474,567 | 1,735,012 | 0.60 |
| Z-spread from price | 97,044 | 90,383 | 100,045 | 10.30 |
| End to end (analyse_book) | 49,573 | 47,409 | 52,706 | 20.17 |

Padded tensor cells per bond (flows plus padding): 358.0 (1,000), 57.4 (100,000), 48.0 (1,000,000).

## Latency

| Measure | p50 | p95 | p99 |
|---|---:|---:|---:|
| Per bond, per chunk of up to 5,000, 1,000-bond book (µs) | 111.40 | 115.65 | 115.73 |
| Per bond, per chunk of up to 5,000, 100,000-bond book (µs) | 14.44 | 124.85 | 190.13 |
| Per bond, per chunk of up to 5,000, 1,000,000-bond book (µs) | 14.22 | 74.99 | 171.26 |
| One bond priced alone with full risk, batch engine (µs) | 1,375 | 3,207 | 4,976 |
| One bond priced alone with full risk, exact Decimal engine (µs) | 18,290 | 80,957 | 278,550 |

The chunk figures cover price, risk, yield, curve price and Z-spread (not tensor building). Chunks are sorted by number of cash flows, so the slow tail is the chunks of 30-year bonds (60 flows each) and the median is the short bonds. A lone bond costs far more per bond than one in a chunk: the work is vectorised, so batching requests is what gives the throughput above.

## Against the exact engine

The `Decimal` reference engine (34 digits) prices 56 bonds a second from a yield and solves 12 yields a second on the same kind of bonds. At 1,000,000 bonds the batch engine is 21,290x faster pricing and 10,479x faster solving yields, and agrees with it to about 1e-13 in price and 1e-15 in yield (`tests/test_batch.py`).
