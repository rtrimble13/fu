# fu performance budgets

Status: planning document, 2026-12-02. The budgets were agreed with the owner before any
code was written. Requirements served: R5, R11.

## The budgets

| Run | Budget |
|---|---|
| Daily incremental run, end to end (read, compute, write the artifact, diagnose) | 10 minutes or less |
| Full-history backfill, 1999 to date | 8 hours or less, resumable |
| Memory, daily run | Under 1 GB expected; hard cap 2 GB |
| Memory, backfill | 1 to 1.5 GB peak expected; hard cap 2 GB |
| Regime run, one as-of date (`fu regime compute`; ADR 0012, Gate B) | Under one minute and under 0.5 GB |
| Regime backfill of the real-time series (`fu regime backfill`) | Under one hour, resumable |

The 2 GB cap is enforced by the scheduler (`MemoryMax=2G` on the systemd unit), because
fu shares its host with the database.

## What was measured before deciding

A throwaway timing spike, run once on a synthetic panel and never committed:

| Item | Value |
|---|---|
| Panel | 525 sessions (one year plus lookback) by 5,300 securities |
| Model | 20 style factors, 30 industries, market factor, constrained WLS |
| Rolling descriptors, whole panel | 0.44 s |
| Winsorize, standardize, orthogonalize, regress, pure-factor weights, specific returns | 16 ms per day |
| One year, total | 4.6 s |
| Peak memory (float64 panels) | 0.64 GB |
| Implied compute for 28 years | about 2 minutes |

The spike left out imputation regressions, diagnostics and all input and output. Real
runs will be several times slower. Even so, compute is two orders of magnitude inside
the budgets. This is the evidence for writing fu in Python
([ADR 0001](adr/0001-standalone-python-package.md)).

**Reading data is the expected bottleneck.** Through the warehouse's HTTP API, one year
of daily market cap for 1,000 securities took 15.5 seconds, and prices were one request
per security. Production runs therefore use duk's bulk reads over a database connection
on the host ([ADR 0006](adr/0006-data-through-duk-results-as-run-artifacts.md)).

The host, measured the same day: 2 vCPU and 3.7 GiB of RAM with about 1 GiB available.
The plan assumes it is rescaled to 4 vCPU and 8 GB before fu runs there.

## Memory design

Memory must depend on the size of a chunk, never on the length of history.

- **Date chunks with a lookback buffer.** A backfill processes one month at a time. Each
  chunk loads its own dates plus the lookback its descriptors need (about 13 months of
  daily data for the longest price window; fundamentals are held as sparse statement
  versions, not as daily panels).
- **float32 panels** for stored outputs and for wide intermediate panels. Regression
  arithmetic is done in float64 on one date's cross-section, which is a few megabytes.
- **No whole-history object.** No step may hold all dates of the exposure panel at once.
  At 150 factors that would be about 44 GB.
- **Streaming writes.** Each chunk writes its Parquet partitions and releases its panels
  before the next begins.
- **State carried between chunks** is small and explicit: the exponentially weighted
  sums for the risk model, the current ESTU membership, and index levels.

Rough sizes: one daily field for 5,300 securities over 13 months is about 12 MB in
float64. A descriptor stage holding 30 such fields is under 400 MB.

## Measured

| Date | Milestone | Run | Result |
|---|---|---|---|
| 2026-12-03 | M4 | One synthetic year, 5,300 securities, 1.38 million exposure rows, chunk reads from Parquet, 4 cores (`scripts/time_exposures.py`) | 76 s; peak 1.34 GB |
| 2026-12-03 | M5 | The same year, a whole run: exposures, 261 regressions, risk model, indices, the artifact written and published (`scripts/time_run.py`) | 86 s; peak 1.52 GB; artifact 344 MB (a transformed column for all 14 styles), state 0.8 MB |
| 2026-12-03 | M5 | The same, with a transformed column only for the orthogonalized styles (ADR 0006, amendment, item 4) | 82 to 88 s; peak 1.43 GB; artifact 257 MB: exposures 154 MB (111.5 bytes per row), descriptors 102 MB (73.8 bytes per row), small files 0.25 MB |
| 2026-12-03 | M8 | The same whole run with the diagnostics computed in it (two runs) | 88.4 s and 89.0 s; peak 1.51 and 1.53 GB; artifact unchanged in size (diagnostic rows 0.27 MB of small files). Against the M5 row above: a few seconds and about 0.1 GB, over the 1.5 GB expected peak and under the 2 GB cap. `fu diagnose` reads only `diagnostic.parquet` and takes well under a second |
| 2026-12-14 | M0b | `fu industries census` 1999 to date on the host (0.13.0): 57 of 336 months in 21.5 hours | About 22 minutes a month, 95% of it the price read, each month re-reading 460 days of lookback (about 16 months of bars). 0.14.0 reads each date once (`fu.data.CarriedPrices`). On the host, `panel_prices` for 1,000 securities took about 6 s for one month and 29 s for 16 months |
| 2026-12-14 | M9 | The same census's other reads (fu#32): statements, universe and filings, each re-read with its 460-day lookback every month | About 2 minutes a month together, from `pg_stat_statements` (one read of about 3 million rows, 49 s a call). 0.15.0 reads them about once a year and slices each month (`fu.data.ReadAhead`); classification once a run. The held statements read costs memory across chunks: about 170 MB for 3 million versions with its text columns dictionary-encoded (310 MB plain), measured on a synthetic table of that size, not on the host |

| 2026-12-14 | EI-14.1, 14.3 | The regime estimator on 800 simulated months of log changes, 10 starts (the size ADR 0012 estimates), and a whole `fu regime compute` on the synthetic composite (362 months, from Parquet) | Estimation 0.2 to 0.4 s, peak resident memory 113 MB; the whole run 0.2 s. At that rate 2,000 as-of dates take under 15 minutes of estimation, before the warehouse reads (one as-of read per date), which are measured on the host at EI-14's exit check |

Reading from the warehouse is not in that figure; fafnir's `scripts/time_panel_reads.py`
measures it on the host. Two changes found by measuring: fundamentals are derived only
for the rows something reads (a chunk's output rows and pending ESTU reviews), and each
read is released as soon as it is consumed. Before them the same run took 2 GB.

## How each milestone is measured

| Milestone | Measurement | Passes when |
|---|---|---|
| M4 exposure engine | Time and peak memory for one year of exposures, full universe, from fixture-scale and then real reads | Inside the daily and backfill budgets pro rata; peak under 1.5 GB |
| M5 estimation engine | The same, adding regressions, risk and artifact writing | One year in under 15 minutes including I/O (so 28 years fits in 8 hours with margin); peak under 1.5 GB |
| M8 diagnostics | Added time for `fu diagnose` on a daily run | Daily total still under 10 minutes |
| M9 pilot | Wall time, peak memory and bytes written for the one-year pilot on the host | Projects to a full backfill of 8 hours or less |
| M9 full backfill | Wall time, peak memory, disk used | Within budget; reported against the estimates |
| M10 daily automation | Wall time and peak memory of scheduled runs over two weeks | Every run under 10 minutes and under the 2 GB cap |

Each measurement is recorded in the pull request that closes the milestone.

## If a budget is missed

1. Profile. Find whether the time is in reading, in fu's arithmetic, or in writing.
   `fu --log-stages` (or `FU_LOG_STAGES=1`) logs each stage's wall time and memory to
   stderr, one `fu-stage` JSON line each, without changing any output (fu#45).
2. Reading: fix it in duk's bulk reads, in fafnir.
3. Arithmetic: vectorize first. Only if that fails, add a compiled kernel with the Python
   version kept as its tested reference
   ([ADR 0001](adr/0001-standalone-python-package.md)).
4. Memory: shorten the chunk before anything else.

The M5 artifact first stored every style's transformed exposure beside its final one,
344 MB for the synthetic year. The approved storage rule (fafnir ADR 0024 §2: the second
value only where it differs) now stores it for the orthogonalized styles alone and
recovers the rest exactly from the final value and the date's re-standardization
constants: 257 MB. Exposure files are at 111.5 bytes per security-date against the
sizing pilot's 104; descriptors at 73.8 against 56, because synthetic descriptors are
noise and compress worse than real ones, which step at filing dates. Over 28 years that
is about 4.3 GB of exposures per model version and 2.9 GB of descriptors shared by
versions, inside the sizing report's 10 to 15 GB for production plus one prior version.
A full-history run on the host measures the real figure.
