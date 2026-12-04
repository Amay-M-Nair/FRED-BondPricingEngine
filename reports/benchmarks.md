# Batch engine benchmarks

Run on 2026-12-05 with `python -m benchmarks.run`: 12th Gen Intel(R) Core(TM) i7-12650H, 16 logical CPUs, Windows-10-10.0.26300-SP0, Python 3.11.9, NumPy 2.4.6. Single process; NumPy's element-wise functions run on one core. A laptop CPU's speed varies run to run with temperature and power state: the Decimal engine measured below ran at about 140 prices a second earlier the same day.

Random books of fixed-rate bonds (mostly semiannual, up to 30 years; `batch.build.random_book`, seed 2026), processed in chunks of 5,000 bonds sorted by number of cash flows. Throughput in bonds per second (higher is better); small books are the best of three runs.

| Operation | 1,000 bonds | 100,000 bonds | 1,000,000 bonds |
|---|---:|---:|---:|
| Build cash-flow tensors | 34,845 | 150,134 | 141,036 |
| Price from yield | 236,407 | 1,162,839 | 1,132,446 |
| Price + full risk | 113,241 | 673,332 | 660,835 |
| Yield from price | 25,627 | 114,696 | 119,141 |
| Price on curve | 270,256 | 1,435,264 | 1,625,158 |
| Z-spread from price | 18,372 | 80,801 | 97,410 |
| End to end (analyse_book) | 10,472 | 45,222 | 51,818 |

Time for 1,000,000 bonds: build cash-flow tensors 7.09 s, price from yield 0.88 s, price + full risk 1.51 s, yield from price 8.39 s, price on curve 0.62 s, z-spread from price 10.27 s, end to end (analyse_book) 19.30 s.

Padded tensor cells per bond (flows plus padding): 358.0 (1,000), 57.4 (100,000), 48.0 (1,000,000).

## Against the exact engine

The `Decimal` reference engine (34 digits) prices 55 bonds a second from a yield and solves 11 yields a second on the same kind of bonds. At 1,000,000 bonds the batch engine is 20,480x faster pricing and 10,579x faster solving yields, and agrees with it to about 1e-13 in price and 1e-15 in yield (`tests/test_batch.py`).
