# fu performance budgets

Status: planning document, 2026-12-02. The budgets were agreed with the owner before any
code was written. Requirements served: R5, R11.

## The budgets

| Run | Budget |
|---|---|
| Daily incremental run, end to end (read, compute, write the artifact, diagnose) | 10 minutes or less |
| Full-history backfill, 1999 to date | 8 hours or less, resumable |
| Memory, daily run | Under 1 GB expected; hard cap 2 GB |
| Memory, backfill | 1 to 1.5 GB peak expected; hard cap 4 GB (2 GB until 2026-12-19) |
| Regime run, one as-of date (`fu regime compute`; ADR 0012, Gate B) | Under one minute and under 0.5 GB |
| Regime backfill of the real-time series (`fu regime backfill`) | Under one hour, resumable |

The caps are enforced by the scheduler (`MemoryMax` on the systemd unit), because fu
shares its host with the database: `MemoryMax=2G` on the daily unit, `MemoryMax=4G` on
the operator's backfill.

**The backfill's cap was raised to 4 GB by the owner on 2026-12-19** (fu#45). The
full-year 2025 run on the host completed under 2 GB with a peak of 1,985 MiB, about 60 MB
short of the cap. Each month's peak is in `read.prices` and rose through the year
(1,912 MB in February, 1,976 MB in November), so a year with more securities or
sessions could pass 2 GB. 4 GB leaves the database its room on the 8 GB host (`shared_buffers`
2 GB). The backfill runs outside the nightly window and alone. Lowering the
`read.prices` peak, for example by streaming a year's bars rather than holding them, is
a follow-up, not a precondition. The daily run's cap is unchanged.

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
| 2026-12-18 | M9 (fu#45) | The first real run on the host: `fu backfill --chunk month`, 2025-01 to 03, fu 0.19.0, fafnir 3.69.0, 8 GB / 4 vCPU, the run capped at 4 GB | January 11 min (budget about 1.4 min a month) and 3.82 GB; February killed at the 4 GB cap and still climbing; at a 2 GB cap killed inside January. Each month: about 2 to 3 min of reads at 350 MB, a plateau of about 5 min at 1.2 GB, then 1 to 2 min to the peak. Every month re-read its whole lookback, because each `--chunk month` run builds its own carried reads |
| 2026-12-18 | M9 (fu#45) | Before the fixes: the fixture shaped like the real reads (`scripts/time_run.py --shape real`: a price read 10,300 securities wide, 4.9 million statement versions, every filing header), 2025-01 to 03, `--chunk month` | 2.72, 3.13 and 3.19 GB, growing month by month as on the host; 29.4 s a month |
| 2026-12-18 | M9 (fu#45) | The same, 0.21.0 | 1.59, 1.60 and 1.67 GB, flat; 25.6 s a month. Every output file the same to the byte |
| 2026-12-18 | M9 (fu#45) | The fixture's whole year, `--chunk year` (one run; the reads carried from month to month), before and with 0.21.0 | Before: 3.35 GB, 28.5 s a month. 0.21.0: 1.66 GB, 20.5 s a month, the year's artifact written in the run (314 MB) |
| 2026-12-18 | M9 (fu#45) | The same year, `--chunk quarter`, 0.21.0 | 1.63 to 1.73 GB per quarter; 24.7 s a month (each quarter reads its lookback again) |
| 2026-12-18 | M9 (fu#45) | The fixture rescaled to the host's reads of that day (14,200 securities wide, 4.57 million price rows a lookback, 4.04 million statement versions of the frame's securities), 2025-01 to 03, `--chunk year`, 0.21.1 and 0.21.2 | `fundamentals` peaked at 1.88, 1.67 and 1.79 GB in 0.21.1, entering month two at 1.57 GB; 0.21.2: 1.46, 1.40 and 1.34 GB, entering at 1.25 GB. Month two's `read.prices` left 1.32 GB, now 0.96; `frame` peaked at 1.55 GB, now 1.19. 26.6 s a month (27.1). Every output file and the run id the same |
| 2026-12-14 | EI-14.1, 14.3 | The regime estimator on 800 simulated months of log changes, 10 starts (the size ADR 0012 estimates), and a whole `fu regime compute` on the synthetic composite (362 months, from Parquet) | Estimation 0.2 to 0.4 s, peak resident memory 113 MB; the whole run 0.2 s. At that rate 2,000 as-of dates take under 15 minutes of estimation, before the warehouse reads (one as-of read per date), which are measured on the host at EI-14's exit check |

Reading from the warehouse is not in that figure; fafnir's `scripts/time_panel_reads.py`
measures it on the host. Two changes found by measuring: fundamentals are derived only
for the rows something reads (a chunk's output rows and pending ESTU reviews), and each
read is released as soon as it is consumed. Before them the same run took 2 GB.

## The first real-data run (fu#45)

What a month held at its peak before 0.21.0, measured on the shaped fixture: the
statements read of every security, decoded to text for the chunk (460 MB) beside the
held read (250 MB); the fundamentals panel, derived for the chunk's 20 rows but
allocated, NaN, for all 335 rows of its lookback (565 MB); the carried prices (220 MB)
and the price frame (175 MB), a column for each of the 10,300 securities with a bar,
though only about two thirds can ever be covered. And about 0.9 GB that nothing used:
Arrow's allocator keeps what it frees for itself, and glibc, after a large block is
freed, serves the next ones from a heap it does not give back, which is why each month
peaked higher than the one before. The fixes, none of which changes a value:

- **Allocators**: `fu` puts Arrow on the system allocator and holds glibc's mmap
  threshold at 128 KB, so a freed panel goes back to the system, and trims the heap
  after each chunk (`fu.memory`). `ARROW_DEFAULT_MEMORY_POOL` or `MALLOC_MMAP_THRESHOLD_`
  set in the environment are left alone.
- **Fundamentals for the rows read**: the panel holds the rows from the first one
  something reads (`FundamentalPanel.first_row`); asking for an earlier row is refused.
- **Narrow before widening**: the frame and every panel after it hold only the
  securities the coverage universe can hold (`fu.universe.coverable_ids`: own share
  class, not a fund or an ETF; the attributes are current ones, the same on every
  session), and the statements read is of the frame's securities alone
  (`ReadAhead.statements(..., security_ids)`): the held read is made for the
  securities asked for, and a later chunk's new listings are added by a read of
  their own (0.21.1; until then the held read was of every security, sliced after).
- Filer status reads the frame's securities' filings only; the currency test and the
  statement rows are built without a Python object per row (a month's fundamentals
  9.9 s to 7.1 s).

What the plateau of phase 2 was: the reads arriving while the carried prices and the
frame are held, about 1.2 GB on the host. The reads themselves are now the largest
items (the held statements, the carried prices); the next cut, if one is needed, is
holding the carried prices' text column encoded.

**Chunk size.** `--chunk month` makes one run a month, and each run builds its own
carried reads: every month pays the whole lookback read (about 16 months of bars), a
year of statements, the universe and the filings again, about 8 minutes on the host.
Inside one run the reads are carried from month to month. Use the default, `--chunk
year`: on the shaped fixture its memory is the same as a month's (1.66 GB with the
year's artifact written) and the reads are paid once a year. `--chunk quarter` costs
four times the reads for no saving in memory. Carrying reads across separate runs was
not done: a run's manifest would then lack the lineage of rows another run read, and
the same run would get another id when resumed.

### Re-measuring on the host

The operator's run, as on 2026-12-18 but at the cap and with the default chunk, from
empty state and output directories, with fu 0.21.2 or later installed at `/opt/fu`
(the other `systemd-run` properties as that day's run):

```bash
sudo systemd-run --unit fu-timing --uid fafnir --gid fafnir --collect \
  -p MemoryMax=2G -p MemorySwapMax=0 \
  -p StandardError=file:$DIR/stages.log \
  /usr/bin/time -v -o $DIR/time.txt \
  /opt/fu/.venv/bin/fu --log-stages --format json backfill \
  --from 2025-01-02 --to 2025-03-31 --chunk year \
  --dsn "host=/var/run/postgresql dbname=fafnir user=fu_app" \
  --sic-map /opt/fu/maps/siccodes49.txt --industry-map /opt/fu/maps/industry_map.csv \
  --config config.json --state-dir $DIR/state --out $DIR/out
```

`--chunk year` makes the quarter one run whose reads are carried from month to month.
Send back: whether it finished or was killed; `Elapsed (wall clock) time` and
`Maximum resident set size` from `time.txt`; `stages.log` (one `fu-stage` line a stage:
each read's time and size, each month's stages, the artifact's write); and the JSON on
stdout (`journalctl -u fu-timing`). Minutes a month are the wall time over three; the
budget is about 1.4, so the full history fits in 8 hours.

### Host measurements

**2026-12-18, fu 0.21.0, `MemoryMax=2G`, `--chunk year`, 2025-01-02 to 2025-03-31:**
killed inside January's `read.statements`, after 10.5 minutes. The held read of
every security was 8.78 million versions of 17,148 securities; the frame's 6,107
securities have 4.42 million of them. Before it, `read.prices` took 283 s (4.77
million rows, 515 MB) and `read.universe` 243 s (16,060 rows).

**The same run with the fix (0.21.1's `ReadAhead`):** `read.statements` 64 s, 4.33
million rows, 443 MB. January completed in 600 s, 8.5 minutes of it the year's
reads, with a peak of 1.98 GB in `fundamentals` (the cgroup's 2,014 MB). February
was killed in `fundamentals`: it began at 1.88 GB, after a `read.prices` of 61 s
that raised the process from 0.94 to 1.64 GB, and `fundamentals` needs about 300 MB
more. A month after the first is about 1.5 minutes (reads 62 s, compute about 30 s).
What a run carries from month to month is the next cut.

**What a run carried into month two, and the cut (0.21.2).** Reproduced on the shaped
fixture rescaled to that day's reads, three things stood beside the chunk's own
arrays when `fundamentals` began, none of them needed:

- **A decoded copy of the statements.** The held read keeps its text columns
  dictionary-encoded, but each answer was a filtered copy decoded back to text (443
  MB on the host, against about 165 MB encoded). The answers now stay encoded, with
  one-byte indices (`ReadAhead.statements`; 38 bytes a version instead of about 100),
  and `fundamental_panel` reads either form. The held read itself fell from 56 to 38
  bytes a version.
- **A sorted copy of the carried prices.** Each answer after the first was the held
  bars, sorted into a new table beside them (322 MB on the host; the host's `read.prices`
  in February raised the process by 0.7 GB). The held bars are now kept in security
  and date order, so the answer shares their buffers; the first answer is the held
  copy too, so the inner read's columns that nothing reads are freed with it.
- **Wider working arrays in `fundamental_panel`** than the values need: dates and
  versions are held in 32 bits and the security ids freed once grouped (about 90 MB
  on 4.33 million versions).

On the fixture, `fundamentals` in month two fell from 1.67 to 1.40 GB, and nothing
after the first month's reads passes 1.40 GB. The higher peaks still in the fixture's
stage log are `FixtureSource` reading its whole statements file for each statements
read (1.86 GB in January), which a warehouse read does not do. From the host's own
numbers, February should enter `fundamentals` at about 1.5 GB and peak near 1.75 GB.
That is an estimate until the host re-runs the quarter.

**2026-12-19, fu 0.22.0, fafnir 3.74.0, `MemoryMax=2G`, `--chunk year`, 2025-01-02 to
2025-12-31 (the full year):** completed, exit 0, all 12 months. Wall 15:21 (the run 917 s),
CPU 48%, artifact 240 MB, peak RSS 1,985 MiB (the cgroup's 2,048 MB includes page cache;
nothing was killed).

| Month | Total | `read.prices` | `read.universe` | `read.statements` | Peak RSS |
|---|---|---|---|---|---|
| January (the year's reads) | 424 s | 273 s | 27 s | 61 s | 1.62 GB |
| February | 69 s | 50 s | 0.01 s | 1.8 s | 1.91 GB |
| March to December | 37 to 45 s each | 20 to 29 s | 0.01 s | about 2 s | 1.89 to 1.98 GB |

`read.universe` fell from 246 s to 27 s with rtrimble13/fafnir#473 (fafnir 3.74.0:
stored trade-date spans and a covering index). A year is about 14.6 minutes, so the
full history (28 years at 2025's size) projects to about 7 hours against the 8-hour
budget, and less where earlier years hold fewer securities. Memory, not time, is now
the constraint: hence the 4 GB cap above.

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
4. Memory: shorten the chunk before anything else. The engine's chunk is a month
   whatever a backfill's `--chunk` says: `--chunk` sets how often the reads are made,
   not the peak (fu#45).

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
