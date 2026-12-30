# Changelog

What changed in each release of fu. Every version that reaches `main` is a release
([ADR 0001](docs/adr/0001-standalone-python-package.md)); the section for a version
is the text of its GitHub release. Write changes under `[Unreleased]` as you make
them; `make bump` turns that section into the release's dated one.

## [Unreleased]

## [0.32.0] - 2026-12-30

- **`fu regime evaluate --confirm-months N`** counts the model's state as contraction only
  from the Nth consecutive reference month at or above `--level`, for the concordance, the
  turning points and the false signals. The default is 1, the rule until now, and gives the
  same results. It is a rule for reading a model's output: no model number and no hash
  changes. The report, its summary and its provenance state it.
- **A regime model may limit outliers** (`outliers` in its document; fafnir's regime
  contract version 2, vendored): each month's value is limited to the window's median plus
  or minus a stated number of robust standard deviations before the estimation. Version
  1's numbers, hash and run ids do not change. `fu regime new --set
  'outliers={"rule":"limit_to_median_mad","max_robust_sd":4}'` adds it to a new version.
- **`fu regime evaluate` reports whether the last run's parameters still recognise each
  past recession.** The real-time path cannot show it. The smoothed output gains the
  column `p_contraction_last_parameters`.

## [0.31.1] - 2026-12-30

- **`fu regime backfill` ends with its report when a date was refused.** The count and
  the list of dates were both passed as `refused`, so raising the error failed with a
  `TypeError`: the command exited 1 with a traceback, after every date had run and been
  recorded. It now exits 4 with the report, and the dates (the first 50) are in
  `refused_dates`. No model number changes.
- **The type check passes on numpy 2.6.0**, whose hints for `np.where` made mypy refuse 12
  returns in `descriptors.py` and `exposures.py`. Each result is now named with its type;
  nothing computed changes.

## [0.31.0] - 2026-12-27

- **Alert limits set on the full history: diagnostics configuration version 5** (ADR
  0008, amendment 2026-12-27; fafnir#512). No model number and no model hash changes.
  - **Every style has its own `winsor_hit_rate` limit**, its highest day in version 4's
    28 years plus 15%. The first limits came from 1999 alone and raised 14,055 alerts.
  - **`max_cooks_distance` has a limit, 3.** It is the one row that showed Symantec's
    market cap, 54 times too large until 2011 (fafnir#515), and nothing judged it.
  - An artifact recorded under an earlier configuration still reproduces under it.
- **`fu registry export --runs RUN ...`** measures each style's first fully observed date
  (ADR 0005) from the model's own runs and records it (fu#75). The runs must start on the
  model's first session and follow one another. Without the option the dates are null, as
  before.
- **Documentation** (M12, fu#73 to #75). Usage guides in `docs/guides/`, whose every
  example a test runs; the README and the documentation index as fu is today; the
  methodology brought up to `us_equity_v1` version 4, its tables held to the published
  model file by a test. Nothing that ships changes.

## [0.30.0] - 2026-12-25

- **A backfill can recompute years already computed** (fu#71; ADR 0006, amendment
  2026-12-25). For input data repaired after it was read. No computed number, run id or
  model hash changes.
  - **`fu backfill --recompute`** computes every chunk of its range again, into a new
    generation of states (`<state_dir>/<model>/gen-<n>/`) from the range's first session
    on. No stored state or artifact is changed. The new runs have their own ids and
    fafnir's loader supersedes the old ones date by date.
  - **Later runs, the nightly included, continue the recompute and never the chain it
    replaces:** a run that starts beyond what the recompute has reached is refused
    (exit 3). An interrupted recompute is resumed by the same command without
    `--recompute`. A plain repeated backfill is still a no-op.
  - **`fu run reproduce`** finds a run's starting state by its sha256, so a replaced run
    still reproduces.
  - **A run id already published with other results is refused** (exit 3). The earlier
    artifact used to be kept and reported as the new run's.
  - The backfill report's rows gain `generation` and `computed_at`.

## [0.29.0] - 2026-12-22

- **The rest of the audit's minor findings** (M9 step 3, the audit of 0.27.0, fu#67:
  R2-2, R2-3, R2-4, R2-7 and R2-8, which the owner deferred from 0.28.0). No computed
  model number and no published hash changes: version 4 still hashes to `5f1f2e35…`,
  and the golden outputs are unchanged.
  - **A model file cannot hide a change from its hash (R2-2).** A style that lists a
    descriptor twice is refused wherever it is built (`fu.model.Style`): the hashed
    document holds the descriptors as a mapping, so the repeat collapsed there while
    the exposure counted it twice, giving other numbers under the same hash and run id.
    A model file with no `config_hash` is refused, since it could not be checked; only a
    built-in version, as built, has none.
  - **A descriptor's definition version is in the hash (R2-7).** The model document
    wrote the constant `"1"` for every factor, so bumping a descriptor's
    `definition_version` left `config_hash` unchanged. A style's definition version is
    now its descriptors': `"1"` while all are at `"1"` (every descriptor today, so every
    document and hash is unchanged), otherwise each one's `code=version`.
  - **A reproduction under another configuration exits 6 (R2-8),** as the runbook says,
    for every chunk: the hash is compared before anything is computed. A later chunk
    used to stop at the stored state's hash check with exit 3.
  - **`cumulative_return_year` is written only for a calendar year the run holds whole
    (R2-3).** It was compounded over the run's own sessions in each year, so a monthly
    chunk wrote a month's return and a nightly run the day's, each labelled as the
    year's. Any run that writes it now writes the same value; a nightly run, a monthly
    chunk and a partial first or last year write none. Its name and shape are
    unchanged, and fafnir needs no change.
  - **`winsor_hit_rate_mean` is the run's mean of the judged `winsor_hit_rate` (R2-4),**
    the style's highest descriptor, not the average of its descriptors (2 to 3 times
    lower for Investment, Leverage, Liquidity and Residual Volatility). Nothing judges
    it; a threshold review on the full history can now read it.
  - **Diagnostics configuration version 4** carries the two changes and version 3's
    thresholds. A configuration recorded before it computes both rows as before, so an
    earlier artifact still reproduces. ADR 0008 and ADR 0009, amendments 2026-12-22;
    ADR 0005, amendment 2026-12-22; the reproduce runbook.

## [0.28.0] - 2026-12-22

- **The guards for the full history** (M9 step 3, the audit of 0.27.0, fu#67:
  findings R2-1, R2-5, R2-6 and R1-3). None changes a computed number or a model hash;
  version 4 still hashes to `5f1f2e35…`.
  - **A backfill refuses another configuration's history (R2-1).** A resumed
    `fu backfill` skipped a chunk whenever a state and an artifact were stored for its
    last session under the model's name and version, without comparing their
    `config_hash`, so a second configuration under the same name reported the first's
    runs as `already_done`. It now refuses (exit 3), naming both hashes.
  - **A killed run's partial is removed by the next run (R2-5).** A run killed without
    its handlers (SIGKILL, an OOM kill under `MemoryMax`) left `.run-<uuid>.partial`,
    about 300 MB for a year chunk, which no later run removed because the name is
    random. Each writer now holds a lock on `.run-<uuid>.partial.lock`, and a new run
    removes every `.run-*.partial` in its `--out` that no live run holds. Nothing else
    in the directory is touched.
  - **`--allow-dirty` is for research runs only (R2-6),** as ADR 0006 says: a daily or
    backfill run refuses it (exit 3), because its manifest names a commit that a dirty
    checkout does not describe. A reproduction may still run dirty; it publishes
    nothing. `FU_GIT_SHA` beside a checkout must name the checkout's commit, and the
    checkout is held to the same rule; it names the commit on its own only where there
    is no checkout.
  - **The M0b coverage gate fails a review date with no ESTU cap (R1-3).** Its share
    was NaN, and `NaN < share` is false, so the date passed. It now fails the gate and
    is reported as the lowest, with a share of `null`.
  - The tests see a clean checkout at a fixed commit (`tests/conftest.py`), so the
    run tests never depend on the state of the tree they run from.

- **The industry map's census stands for versions 2 to 4** (the owner, 2026-12-21,
  after M9 step 3's finding R1-2), and the map's whole-history merge rule is stated as a
  look-ahead (finding R1-1): ADR 0004 amendment 2026-12-21, methodology §12,
  `maps/README.md`. No number changes.

- **`us_equity_v1` version 4 is published** (2026-12-21, on the owner's authorization,
  through `fu-host`; config_hash `5f1f2e35…`). `models/us_equity_v1-4.json` and its
  registry file are the published files synced into fafnir, byte for byte (sha256
  `87a99330…` and `aabd5b79…`).

## [0.27.0] - 2026-12-21

- **Winsorizing among nonzero values; `us_equity_v1` version 4 winsorizes Dividend
  Yield among the payers** (ADR 0008, amendment 2026-12-21; the review of version 3's
  pilot). A new model setting, `winsor_among_nonzero`, names descriptors whose median
  and MAD are taken over the ESTU's nonzero values, with a zero left as it is. From
  1999-07-01 half the ESTU paid nothing, the MAD over every value was 0, and the 5-MAD
  rule clipped nothing at all. The setting is left out of the hashed configuration
  when empty, so versions 1 to 3 keep their hashes; a name the model does not use is
  refused. `models/us_equity_v1-4.json` is version 3 with
  `--set winsor_among_nonzero=dividend_to_price_capped` (config_hash `5f1f2e35…`), a
  draft.
- **Diagnostics configuration version 3:** the winsor hit rate's own thresholds for
  `profitability` 0.18, `investment` 0.18 and `leverage` 0.16 (ADR 0008, amendment
  2026-12-21). The per-style row takes a style's highest descriptor and read 11–12%
  for the first two in version 3's pilot, so the general 0.10 rule fired on about 190
  of 252 days. Thresholds are not in the model's hash.

- **`us_equity_v1` version 3 is published** (the owner, 2026-12-21; config_hash
  `bb81d205…`). `models/us_equity_v1-3.json` and its registry file are the published
  files synced into fafnir, byte for byte (sha256 `61dd7475…` and `39b81439…`).

## [0.26.0] - 2026-12-21

- **`us_equity_v1` version 3 caps the dividend yield** (ADR 0005, amendment 2026-12-21;
  the review of version 2's pilot). A new raw descriptor `dividend_to_price_capped` is
  `dividend_to_price`, missing above 25% (kept at 25%), so a liquidating distribution in
  the cash-flow statement's dividends paid is not read as a yield; the style imputes it
  by its recorded rule. `models/us_equity_v1-3.json` is made from version 2 with
  `--style dividend_yield=dividend_to_price_capped:1.0` (config_hash `bb81d205…`), a
  draft. Versions 1 and 2 and `dividend_to_price` are unchanged.
- **`us_equity_v1` version 2 is published** (the owner, 2026-12-20; config_hash
  `832fb34c…`). `models/us_equity_v1-2.json` and its registry file are the published
  files synced into fafnir, byte for byte. The new-version runbook says how to publish
  on the host without changing the deployed checkout.

## [0.25.0] - 2026-12-20

- **`us_equity_v1` version 2 restates NASDAQ's pre-2004 volume in Liquidity** (ADR 0005,
  amendment 2026-12-20; the M9 pilot review). New raw descriptors `stom_adj`, `stoq_adj`
  and `stoa_adj` divide a NASDAQ bar's volume by Gao and Ritter's (2010) divisor for its
  session: 2.0 before 2001-02-01, 1.8 to 2001-12-31, 1.6 in 2002–03, 1.0 from 2004. The
  venue is the security's exchange today. Version 2's Liquidity uses them at version
  1's weights; `models/us_equity_v1-2.json` is remade (config_hash `832fb34c…`, was
  `6702adbc…`), still a draft. Version 1 and `stom`, `stoq`, `stoa` are unchanged.
- **`fu model new --style CODE=D:W,...`** gives a style of the source new descriptors in
  place: its code, order and orthogonalization stay.
- A descriptor may declare `universe.exchange_code_current` as an input; the
  descriptor context carries each column's exchange.

## [0.24.0] - 2026-12-20

- **The winsor hit rate is judged per style** (ADR 0008, amendment 2026-12-20; the M9
  pilot review). A new per-date, per-style row, `winsor_hit_rate`, is judged at 0.10,
  with its own threshold for `nonlinear_size` (0.40), `dividend_yield` (0.30) and
  `earnings_yield` (0.20), the styles that clip more by their shape. On the 1999 pilot
  `max_winsor_hit_rate` breached every day; it is still written, and no longer judged.
  A diagnostics rule may name one factor (`factor_code`). Diagnostics configuration
  version 2; thresholds are not in the model's hash, so no model version changes. An
  artifact written before these rows reproduces under its recorded configuration.
- The pilot review's other decisions are recorded in ADR 0008: no return trimming, the
  descriptor weights as published, and value as book-to-price alone.

## [0.23.0] - 2026-12-20

- **`us_equity_v1` version 2, a draft: the filer forms EDGAR writes** (ADR 0003,
  amendment 2026-12-20; the M9 pilot's ESTU gate). `models/us_equity_v1-2.json` is
  version 1 with the domestic filer family extended by:
  - EDGAR's spelling of the small-business reports (`10KSB`, `10QSB`, `10KSB40`,
    `10KT405`), which version 1's `10-KSB`, `10-QSB` and `10-KSB40` never matched.
    About 1,000 securities a year in 1996–2007 were held unknown, so outside the
    ESTU.
  - The forms only a domestic issuer files: registration (S-1, SB-2, S-3, S-3ASR,
    S-4, S-11, 10-12B, 10-12G, 10SB12B, 10SB12G), current reports (8-K, 8-K12B,
    8-K12G3) and proxies (DEF 14A, DEFM14A, PRE 14A).

  Version 1 is published and unchanged; publishing version 2 is the owner's decision.
  A company whose current CIK is a later successor stays outside the ESTU until that
  registrant's first filing: a stated limitation (methodology, section 12).
- **`fu model new --set` takes a list setting**: `KEY=A,B,C` sets the whole list,
  `KEY+=A,B` appends to the source's. An empty, repeated or present item is refused.
- **`scripts/measure_estu_attributes.py --model-file`** measures a given model version
  (a built-in `NAME@VERSION` or a model file, hash-checked); the default stays
  `us_equity_v1@1`.

## [0.22.2] - 2026-12-20

- **The license is an SPDX expression.** `pyproject.toml` says `license = "MIT"` with
  `license-files = ["LICENSE"]` in place of the `{ file = "LICENSE" }` table, which
  setuptools deprecates and stops supporting on 2027-02-18, and the build requires
  setuptools 77 or later, the first release that accepts the new form. No computed
  value changes.

## [0.22.1] - 2026-12-19

- **A built-in model version exports as published by name** (ADR 0009, amendment
  2026-12-19; fu#45, M9). `--model-file` on the run commands and `fu registry export`
  also takes `NAME@VERSION` of a built-in version, as `--base-model` already did:
  `fu registry export --model-file us_equity_v1@1` writes the registry file that
  publishes version 1 in fafnir, with the same `config_hash` as the plain export.
  fafnir loads a backfill run only of a published version, and nothing could export
  version 1 as published before. The plain export still says `draft`, and `--config`
  is still refused beside a published version.

## [0.22.0] - 2026-12-18

- **The model industries have descriptive names** (ADR 0004, amendment 2026-12-18; the
  owner's labels). `maps/ff49_neighbours.csv` gains a `label` column naming the model
  industry whose group stands on that row's industry; `fu industries build` uses it, and
  a row without one keeps French's short name. `maps/industry_map.csv` is relabelled:
  the same 26 groups, now Metals & Mining (was Steel), Capital Goods (Mach), Restaurants
  & Leisure (Meals), Food, Beverages & Tobacco (Food) and so on (`maps/README.md`). Its
  `industry_map_sha256` and the industry factor codes change (`ind_metals_mining` for
  `ind_steel`); no model version was published on the old names.
- Two names that would give one industry factor code are refused, when the order is read
  and when the map is built. `industry_map.csv` is written and read as CSV, so a name
  may hold a comma; a map that names a Fama-French code twice is refused.

## [0.21.2] - 2026-12-18

- What a year run carries from month to month is no longer copied beside the chunk
  (fu#45). On the host (0.21.1 at the 2 GB cap) January completed and February was
  killed in `fundamentals`, which began at 1.88 GB. On the fixture rescaled to the
  host's reads, month two's `fundamentals` peak fell from 1.67 to 1.40 GB, and month
  two's `read.prices` from leaving 1.32 GB to 0.96 GB. **No output changes**: every
  artifact file and the run id are the same, and the golden tests pass unchanged.
  - `ReadAhead.statements` answers keep the text columns dictionary-encoded, as held,
    with one-byte indices: decoded, the same values. A decoded copy of the year's
    versions (443 MB on the host) was made for every chunk. `fundamental_panel`
    reads either form.
  - `CarriedPrices` keeps its held bars in security and date order, so an answer
    shares their buffers instead of being a sorted copy beside them (322 MB on the
    host); the first answer is the held copy too, with the price columns the engine
    reads.
  - `fundamental_panel` holds dates and versions in 32 bits and frees the security
    ids once grouped.
  - `scripts/time_exposures.py`'s shaped fixture matches the host's reads of
    2026-12-18: 14,200 securities wide, 4.04 million statement versions for the frame.

## [0.21.1] - 2026-12-18

- The held statements read is of the securities asked for, not every security
  (fu#45). On the host a run at the 2 GB cap was killed inside it: every security's
  versions were 8.78 million rows of 17,148 securities, against 4.42 million for the
  frame's 6,107. `ReadAhead.statements` now reads the securities a request names, and
  a later request naming others (a chunk's new listings) adds them with a read of
  their own over the held range, merged in security order. **No output changes**:
  every answer is still fafnir's own answer to the request, and the golden tests pass
  unchanged. The manifest lists the added reads' lineage blocks after the first.
  On the host the read fell to 4.33 million rows (443 MB, 64 s) and January
  completed at the cap; February is still killed, in `fundamentals`
  (`docs/performance-budgets.md`, "Host measurements").

## [0.21.0] - 2026-12-18

- A backfill month fits the 2 GB cap again (fu#45). On a synthetic fixture shaped like
  the warehouse's reads (a price read 10,300 securities wide, 4.9 million statement
  versions, every filing header), a month peaked at 2.7 to 3.2 GB, higher each month,
  as the host's first real run did (3.8 GB in January, killed at 4 GB in February). It
  now peaks at 1.6 to 1.7 GB, flat, and a whole year in one run (`--chunk year`) at
  1.66 GB; a month's compute fell from about 29 s to 21 to 26 s. **No output changes**:
  every artifact file is the same to the byte, and the golden tests pass unchanged.
  - Freed memory goes back to the system (`fu.memory`): the `fu` command puts Arrow on
    the system allocator, holds glibc's mmap threshold at 128 KB and trims the heap
    after each chunk. About 0.9 GB had been kept by the allocators and grew from month
    to month. `ARROW_DEFAULT_MEMORY_POOL` and `MALLOC_MMAP_THRESHOLD_` set in the
    environment are left alone.
  - The fundamentals panel holds only the rows something reads, from
    `FundamentalPanel.first_row` (a chunk's 20 rows, not its 335); `at()` maps frame
    rows and refuses an earlier one.
  - The frame and every panel after it hold only the securities the coverage universe
    can hold (`fu.universe.coverable_ids`: own share class, not a fund or ETF).
  - The statements slice holds only the frame's securities: every `Source.statements`
    takes `security_ids`, and `ReadAhead` filters its held read before decoding text.
  - Filer status reads the frame's filings only; the currency test and the statement
    rows are built without a Python object per row.
- `scripts/time_run.py --shape real` writes that fixture (`write_real_fixture` in
  `scripts/time_exposures.py`) and `--chunk` times `fu backfill`'s loop; the report
  has each run's time and peak. The fixture's universe and filings reads no longer
  read the whole price file in a timing run.
- Guidance: backfill with the default `--chunk year`. Each `--chunk month` run reads
  its whole lookback, a year of statements, the universe and the filings again (about
  8 minutes a month on the host); inside one run they are carried from month to month,
  at no cost in memory.

## [0.20.0] - 2026-12-18

- Stage logging for timing runs (fu#45): `fu --log-stages ...` (or `FU_LOG_STAGES=1`)
  writes one `fu-stage` JSON line to stderr as each stage of a run ends: every read
  (with its rows and Arrow size), the price frame, filer status, fundamentals,
  industries, the ESTU, descriptors and exposures per monthly chunk, then the
  estimation, the artifact's rows, diagnostics, the state and the artifact's write, and
  the whole run. Each line gives the wall time, resident memory at the end, the peak
  sampled while the stage ran, Arrow's allocated bytes and the process's peak so far.
  Off by default. Nothing reaches stdout, an artifact or a manifest: a run publishes the
  same bytes with it on (a test holds that).

## [0.19.1] - 2026-12-18

- A run that starts on the model's first date no longer asks the warehouse for the
  empty range before it. duk refuses a range that ends before it starts, so on the
  host such a run stopped before reading anything (`DataSourceError: end date
  2025-01-01 precedes start date 2025-01-02`, the first timing run, 2026-12-18), and so
  would the full backfill from 1999-01-04. The fixture source answered the same range
  with no rows, which is why the tests did not catch it; a new test refuses it as duk
  does. The outputs are unchanged. The manifest of such a run no longer lists the empty
  calendar read.

## [0.19.0] - 2026-12-17

- French's `Siccodes49.txt` committed as `maps/siccodes49.txt`, byte for byte (sha256
  `5d0c29b0…c24827f`, downloaded 2026-12-11; the file fafnir loaded as `ff49-v1`), with
  `maps/README.md` and a test pinning its hash. Status text brought up to date.
- The model's industry map, `maps/industry_map.csv`: 26 industries, built by `fu
  industries build` from the host's census of 1999-01 to 2026-11 (ADR 0004, amendment
  2026-12-17; the groups and their sizes are in `maps/README.md`). A test pins its hash.
- The neighbour order sends Unmapped (SIC codes in no Fama-French range) to BusSv first,
  then Other: Other goes to Util since 0.18.1, and none of the unmapped codes is a
  utility. No code changed, and no model version used the earlier order.

## [0.18.1] - 2026-12-16

- The neighbour order in `maps/ff49_neighbours.csv` is approved by the owner (ADR 0004,
  amendment 2026-12-16). One row changed from the draft: Other (49) now merges into Util
  first, because the SIC codes it holds (4950 to 4991: waste, steam and cogeneration)
  are utility-like. No computed value changes until the map is built from the census.
- Two annotations for mypy 2.5.0, which CI now installs: the index array of a
  pure-factor weight (`fu.estimation`) and the quadratic-spectral kernel's output
  (`fu.diagnostics.timeseries`). No computed value changes.

## [0.18.0] - 2026-12-14

- `fu regime evaluate`, the regime model's review report, EI-14.4 (`fu.regime.evaluate`;
  ADR 0012, decisions 14, 15 and 18). It takes a version's runs (`--runs`, artifacts or
  directories of them; a run of another version is refused) and reads NBER's label
  (`--nber USREC|USRECM`, latest: ex post, labels only). The real-time path is the
  first run's filtered probability per reference month. Against it the report gives
  Harding-Pagan concordance of `P(contraction) >= --level` with NBER's states, the
  quadratic probability and log scores (nothing clipped), each NBER turn's detection
  (the first run after the turn to cross the level, its lag in months from the turn and
  from NBER's announcement where fafnir serves it), false signals, and the parameters'
  path. Each is given for all months and for genuine and pseudo real time apart (a run
  whose input rested on `lag_rule` values). The smoothed probabilities (the Kim smoother
  over the last run's input and parameters, refused unless the read is the one that run
  digested) appear here only, labelled "smoothed (uses data after each month; evaluation
  only)". Nothing is projected past a run's reference month (EI-R15). Research outputs
  in an empty `--out`, with `--report` and `--dry-run`. Tests: the measures worked by
  hand, the labels, no forecast in any output, the bases apart, determinism, and the
  refusals. No run's output changes.

## [0.17.0] - 2026-12-14

- The regime model kind, EI-14.2 (`fu.regime.model`; ADR 0012, decisions 17 and 18,
  and its amendment of 2026-12-14). fafnir's regime manifest contract
  (`regime-manifest.schema.json`, contract version 1, rtrimble13/fafnir#348) is
  vendored byte for byte, with its checksum and fafnir's example manifest. A regime
  model version is a document whose fields that contract fixes; its hash is
  `fu.artifacts.registry.regime_config_hash` (the canonical JSON of the whole document,
  fafnir's rule; a test pins fafnir's example hash), beside the factor models' hash,
  which is unchanged. `fu regime new` writes a draft model file: the first version's
  proposal (the coincident composite's monthly log change alone, Gate B) or a version
  made from another with `--set`, never over an existing file and never one that
  changes nothing. `fu regime publish FILE --yes` publishes it once, the owner's
  decision; without `--yes` or `--dry-run` it exits 2. An edited file is refused.
- Regime runs and their artifacts, EI-14.3 (`fu.regime.run`; ADR 0012, decisions 8, 11
  to 13, 16, 19 to 21, and its amendment of 2026-12-14). `fu regime compute --as-of T`
  reads the coincident composite as known at `T` through `fu.data` (strict; a month
  resting on a `lag_rule` value not yet published at `T` is refused, and a research
  run may include it with `--include-lag-rule`, which its manifest marks), estimates on
  the expanding window ending at the last month known, and writes an artifact under
  fafnir's regime contract: the reference month's filtered probabilities, the
  parameters and the manifest (the model document, the input record and its digest,
  the window, every start's convergence record, the lineage). A refused estimate exits 4
  with the record and no artifact; a draft runs only as research. `fu regime backfill`
  runs each as-of date at which the composite's usable vintage changed, resumably.
  `fu run reproduce` reproduces a regime run (exit 6 on a mismatch) and needs no maps
  for one; for a factor run it now says which maps are missing instead of failing to
  parse. `fu.data`: the fixture serves a stored composite and `value_exact`, and both
  sources read a series' vintage dates. Tests: the four leakage perturbations and the
  truncation check, the `lag_rule` refusal and marking, `USREC` isolation, the
  artifact's contents (EI-R15), the contract, determinism, reproduction, refusal and
  the backfill. No factor run's output changes.

## [0.16.0] - 2026-12-14

- The Markov-switching estimator of the business-cycle regime model, EI-14.1
  (`fu.regime.switching`; ADR 0012, decisions 5 to 10). Two states, contraction and
  expansion, each with its own mean and variance, a first-order chain and the ergodic
  start; the contraction state is the lower-mean one by construction. Maximum
  likelihood through the Hamilton filter with an exact gradient (the Fisher identity
  through Kim's smoother), scipy's BFGS on the standardized series (so the tolerances do not depend
  on its units) from starts derived from its quantile splits and a seeded generator, never from NBER dates. Every start's convergence is
  recorded, and an estimate is refused (`SwitchingRefused`) when a standard deviation
  is at its floor, no start at the best value converged, the gradient there is above
  tolerance, or too few starts agree. Standard errors from the observed information.
  The Kim smoother is labelled evaluation only, and nothing is projected past the last
  month. Generic code: it imports nothing else from fu, and the isolation test covers
  it. Tests: a three-month filter worked by hand, a recovery test on a simulated
  two-state series with tolerances from the sample size, byte-identical runs, planted
  degenerate and non-converging inputs refused. statsmodels' Markov-switching regression
  is the test-only cross-check of the likelihood, filter and smoother (settled here).
  Nothing calls the estimator yet; no computed value elsewhere changes.

## [0.15.0] - 2026-12-14

- The engine and the industry census read statements, the universe and filings about
  once a year instead of once a month (`fu.data.ReadAhead`, composed with
  `CarriedPrices` by `fu.data.chunk_source`). Each chunk asked fafnir for all three
  again with its 460 days of lookback. On the host that came to about 2 minutes a
  month after the price fix of 0.14.0 (fu#32). Unlike `panel_prices`, none of the
  three derives a value from its range: fafnir returns a row or not by a plain filter
  on its own columns. So one read reaching up to 366 days past a chunk (never past the
  run's last day) serves the chunks after it, each sliced by fafnir's own test:
  a statement version where `known_from <= end` and `known_to` is null or after the
  start, with the splits of the securities kept; a filing dated on or before the end.
  The universe and filings answers can also hold securities with no bar in a chunk;
  the engine reads both only through the chunk's own securities, so those rows never
  reach a value. `panel_classification` takes no range and is read once per run. A
  test source applying fafnir's rules checks every chunk of a 36-month run, over
  knowledge intervals that open and close on the chunks' edges, against the plain read
  row for row, and every golden chunk's inputs (fundamentals, filer status, universe,
  coverage) are compared with those read plainly. No computed value changes; golden
  outputs and the leakage test are unchanged. As in 0.14.0, a manifest still records
  every read as duk returned it, but a run of more than one month makes fewer and
  longer reads, so its run id differs from 0.14.0's for the same range. Memory: the
  held statements read is kept with its low-cardinality text columns
  dictionary-encoded; for a read of about 3 million versions that is about 170 MB
  held across chunks (310 MB plain), so a run's peak rises by about that much.

## [0.14.0] - 2026-12-14

- The engine and the industry census read each date's prices once
  (`fu.data.CarriedPrices`). A monthly chunk asked fafnir for its month with 460 days
  of lookback, so each bar was read about sixteen times. On the host, that price read
  took about 95% of the census's database time: 20.6 of its first 21.5 hours, about
  22 minutes a month. The chunks now share one carried read. Each one reads only the
  dates the chunk before it did not reach, and drops bars before its own lookback.
  fafnir's read is not a pure date filter. A security's first bar in a range takes
  its return, previous trade date and sessions spanned from the bar before the range,
  and only within 400 days (`mart.fn_total_return_panel`). So a held bar is answered
  as a read from the chunk's own start would answer it: nulled where that bar is too
  far back, or read again by security where only fafnir can tell (a listing's first
  months, a return after a gap of over 400 days). A test source that applies fafnir's
  rule checks every chunk of a 54-month run against the plain read, row for row; with
  the correction switched off, five tests fail. No computed value changes, and the
  golden outputs are unchanged. What a manifest records changes: its inputs are still
  every read the run made, as duk returned it, but a run of more than one month now
  makes fewer and shorter price reads, so its run id differs from 0.13.0's for the
  same range. `Source.prices` takes an optional `security_ids`, and `Read` carries
  `more_lineage`.

- `scripts/compare_french_factors.py`, for the M9 pilot review: the model's market,
  size, value and momentum returns (run artifacts, or the stored returns through duk)
  against Kenneth French's published daily factors (Mkt-RF, SMB, HML, Mom; his CSV
  files as downloaded), with the expected sign of each pair (size against SMB is
  negative). Per pair: sessions in common, daily and monthly correlation, the slope of
  fu's return on French's, annualised volatility, and whether the sign is the expected
  one. No pass mark. A script: nothing that ships changes.

## [0.13.0] - 2026-12-13

The tools that build the model's industry map from real ESTU counts, and the measurement
for fafnir's M0b gate. New commands, so a minor release; no model output changes and the
golden outputs are unchanged.

- `fu industries census`: the ESTU's names per Fama-French industry (and the unmapped
  bucket) on every review date over a range, the counts the industry map is built from
  (ADR 0004, amendment 2026-12-13). It runs the engine's own reads and ESTU rule one
  month at a time (`fu.exposures.chunk_inputs`, shared with the engine), so a count is
  what a run sees. Alongside the model's ESTU it follows the ESTU without the
  classification condition and reports the share of its market cap with a `filed` or
  `carried_back` SIC interval on each review date: fafnir's M0b gate (95% from 1999),
  which the model's own ESTU meets by construction. Writes `industry_counts.csv`,
  `coverage.csv` and `census.json` (the SIC map's checksum, the ESTU rule, the code and
  every read's lineage) to an empty directory; prints the gate and the thin industries.
- `fu industries build`: ADR 0004's merge on a census's counts with the model's
  neighbour order; writes the `ff_code,model_industry` file `--industry-map` reads, and
  reports each merge and each model industry's counts after it. Refuses a census taken
  with another SIC map, and a neighbour file whose names are not the SIC map's.
- `maps/ff49_neighbours.csv`: a draft neighbour order for the 49 industries and the
  unmapped bucket, every industry with a fallback. A model decision for the owner.
- `fu.universe.estimation_universe` takes `require_industry` (default True, the
  model's rule). No model output changes: the golden outputs are unchanged.

- Tests: the robust Bai-Perron is checked against Bai and Perron's own published table
  for the U.S. real rate (Table 8 of their 1998 working paper, Cahier 9807, the version
  of their 2003a paper the session could read): the three break dates, the number of
  breaks, every verdict at 5% and the regime means match exactly; the statistics are
  within 2.8% of the printed ones, a gap recorded in the test (ADR 0011, amendment for
  #25's published table). Issue #25's criterion 2. Nothing that ships changes.

## [0.12.0] - 2026-12-09

The HAC-robust Bai-Perron (rtrimble13/fu#25; ADR 0011, amendment for #25). It changes
the break dates and statistics `fu macro series` reports, so it is a minor release; no
model hash moves and the golden outputs are unchanged.

- `fu.diagnostics.timeseries.bai_perron_robust`: Bai and Perron's (2003a) robust tests,
  as Perron's own code computes them, for a pure structural change model. supF(k),
  UDmax, WDmax and the sequential supF(l+1 | l) are Wald statistics on the regimes'
  coefficient differences with a HAC long-run covariance (quadratic-spectral kernel,
  Andrews' AR(1) plug-in bandwidth, optional VAR(1) prewhitening and recolouring,
  long-run covariances by regime or over the sample), at the same global SSR minimizers
  as `bai_perron`, scaled so the same tables apply. Every option is a required
  argument, recorded on the result with `robust=True`; each test records its
  bandwidths. On the real rate it reproduces mbreaks' printed output to every decimal
  shown; the comparison with Bai and Perron's published robust table is still open.
- `bai_perron` is unchanged, bit for bit, but for its rank check, which is now made on
  the centred, column-scaled design its sums of squares are computed on: a regressor
  far from zero in its own units, or in tiny units, is no longer refused as rank
  deficient. The other procedures' rank check is unchanged.
- `fu macro series` reports the robust breaks of a mean shift in each series, with
  Perron's defaults (prewhitened, regime variances), and states the options in the
  summary, the series table (`breaks_options`) and every label; the dates are no longer
  marked as not to be acted on. The 0.11.0 non-robust result (the series on its own
  lag) is kept beside it, labelled secondary: `n_breaks_secondary`,
  `breaks_secondary_robust`, `breaks_secondary_label`, a `result` column in the breaks
  table, and `summary.breaks.secondary`. The series is no longer standardized first.
- Measured size: with Perron's defaults on a stationary AR(1) (rho 0.5, no break),
  supF(1) at 5% rejects about 7% of series of 360 to 480 months and 14% of 120, against
  50% and more for the non-robust test (ADR 0011, amendment for #25, item 8).

## [0.11.0] - 2026-12-09

EI-7.5 and 7.6: the macro diagnostics and the `fu macro` commands (ADR 0011, amendment
for EI-7.5 and 7.6; ADR 0010, amendment of 2026-12-09; issues #16 and #17). They write
research outputs, never a run artifact: no computed value of the model changes, no model
hash moves, and the golden outputs are unchanged.

- `fu.diagnostics.macro`: factor betas on indicators, rolling and over the whole sample,
  raw and shrunk toward zero across factors (Vasicek's form, the weight reported);
  candidate security betas over the ESTU, shrunk toward their cap-weighted mean, with
  coverage (names and cap), dispersion against sampling error, and collinearity against
  the model's styles; collinearity among indicators; predictive regressions of the
  compounded log return over the next `h` months (Newey-West or Hodrick errors,
  Stambaugh at one month, an expanding-window out-of-sample R² with Clark-West); the
  real-time against revised comparison; premia by state with a HAC difference test; and
  each indicator's ADF, KPSS, half-life, Bai-Perron breaks (not robust, and labelled so
  until #25) and NBER concordance (ex post). Every tested grid reports its family size
  and Benjamini-Hochberg and Romano-Wolf adjusted p-values. Every result states its read
  mode, whether `lag_rule` values were included, in-sample or out-of-sample, and its
  shares by `vintage_source` and `dated_by_rule`.
- `fu macro series`, `fu macro betas`, `fu macro predict` (`--compare-revised`) and
  `fu macro premia` (`--label-rule`, `--nber USREC|USRECM`; `--regime-artifact` is
  planned for EI-14 and exits 1). Outputs are Parquet tables, `summary.json`,
  `provenance.json` (version, commit, every read's lineage, the mode, every parameter
  and the bootstrap's seed) and Markdown with `--report`, in an empty `--out`, written
  in place only at the end; `--dry-run` writes nothing. Every indicator states its
  transform; the lags, window, horizons, error method, first out-of-sample window, and
  the bootstrap's `--seed`, `--block-length` and `--n-boot` are required. A recession
  label in `--indicators` exits 2; a strict read that withholds `lag_rule` values in the
  range, a gap inside a sample, and factor returns from two model versions or
  overlapping runs exit 3.
- Factor returns come from run artifacts (`--artifact`) or, new in `fu.data`, from
  fafnir's stored returns through `duk.datasource.factors.factor_returns`
  (`--model NAME@VERSION`; fafnir 3.22.2 or later, checked for this read only), with a
  `FixtureSource` table for tests.
- The leakage test covers the macro outputs: the four indicator perturbations, and
  factor returns changed after the cut, leave every result as of the cut unchanged bit
  for bit, on a long synthetic fixture (`tests/macro_support.py`).

## [0.10.0] - 2026-12-09

EI-7.1 to 7.3: the generic time-series diagnostics layer (ADR 0011, amendment of
2026-12-09; issues #12, #13 and #14). It is a library module that nothing in a run calls
yet. No computed value of the model changes, no model hash moves, and the golden outputs
are unchanged.

- `fu.diagnostics.timeseries`, on numpy and scipy alone, importing nothing else from fu
  (a test holds it to that, as it does `fu.diagnostics.regression`). Every result is a
  frozen dataclass stating its statistic, p-value or critical value, the distribution
  it was read from, the observations and the lags. An input that breaks a procedure's
  assumptions (missing values, a constant or collinear regressor, too short a sample,
  an exact fit, a negative long-run variance) raises `TimeSeriesInputError` instead of
  returning a number.
- Inference, stationarity, persistence and causality (#12): `ols_newey_west` (Bartlett
  weights, a stated lag or the Newey-West 1994 rule from `newey_west_lags`, t with
  n − k degrees of freedom as in Stata's `newey`); `ols_hodrick` (Hodrick 1992 1B
  standard errors for overlapping long-horizon returns); `adf` (a stated lag or AIC or
  BIC on a common sample, MacKinnon 1994 p-values and MacKinnon 2010 finite-sample
  critical values, both tables in the module with their sources);
  `kpss` (the KPSS 1992 critical values, the p-value interpolated and stated as a
  bound outside the table); `ar1` (the half-life, with Kendall's bias correction) and
  `stambaugh` (the predictive slope corrected for Stambaugh's bias); `granger`.
- Forecast evaluation, concordance and multiple testing (#13): `campbell_thompson`
  (out-of-sample R² with the Clark-West test), `clark_west`, `diebold_mariano` (with
  the Harvey-Leybourne-Newbold correction), `concordance` (Harding-Pagan, with a HAC
  t-statistic), `benjamini_hochberg`, and `romano_wolf` (step-down adjusted p-values
  over a Politis-Romano stationary bootstrap drawn from a `numpy.random.Generator`
  seeded explicitly: the same seed gives the same result).
- Structural breaks (#14): `bai_perron` (break dates by dynamic programming, supF(k),
  UDmax, WDmax and the sequential F(l+1|l) test, read against Bai and Perron's 2003
  critical values, held in the module and exposed through `bai_perron_critical_value`)
  and `cusum` (Brown-Durbin-Evans recursive residuals, the 1%, 5% and 10% boundaries).
  Bai-Perron is not robust to serially correlated or heteroskedastic errors, and every
  result says so (`robust=False`); a robust version is rtrimble13/fu#25.
- Tests check every procedure against a published or independently computed value
  (Stata, R, gretl, the source papers' tables and examples) or a formula written out by
  hand, and against statsmodels where it covers the procedure; seeded simulations check
  that planted effects and breaks are found and that nulls hold their size.
- statsmodels joins the `dev` extra as a test-only reference; a test holds that no
  module under `src/` imports it. The runtime dependencies are unchanged.

## [0.9.0] - 2026-12-09

The indicator read (EI-7.4, rtrimble13/fu#15; ADR 0011 decisions 8 to 12). No computed
value changes: the factor pipeline and the golden outputs are untouched.

- `fu.data` reads economic indicators through fafnir's library read
  `duk.datasource.macro.panel_indicators` (`DukSource.indicators`), and `FixtureSource`
  computes the same answer from a file of vintages by fafnir's rules. A read states its
  mode, real time (session or month-end grid), as of a date (native grid) or latest
  (revised), and is refused without one (exit 2).
- Reads are strict: a `lag_rule` value is left out as of a date on or before its
  `realtime_start`. `include_lag_rule=True` reads it there (fafnir's `dated`); every
  row it reaches is marked `dated_by_rule`, and the read's summary reports the share of
  observations by `vintage_source` and `dated_by_rule`.
- Every answer is checked on read (exit 3 otherwise): the column contract, the lineage
  block against the request and nothing withheld, no value used on or before the day
  it was known, and no `dated_by_rule` value in a read that did not ask for one.
- The read needs fafnir 3.31.0 (`MIN_FAFNIR_INDICATORS`) and checks it itself; the
  factor pipeline still needs only 3.20.0.
- The golden fixture gains a synthetic indicator panel (vintages, a `lag_rule`
  stretch, a same-day release, a withdrawn value), and the leakage test covers the
  indicator reads in four perturbations, with two mutations it must catch.

## [0.8.1] - 2026-12-05

Attribution refuses two inputs it used to take silently. No computed value changes for
inputs it accepts.

- `fu.analysis.performance_attribution` refuses exposures that skip a session: it took
  consecutive exposure dates as consecutive sessions, so a read with a gap paired the
  day before it with the day after and dropped the missing day's return from the
  total without a word. A factor return dated inside the gap shows it; a session
  missing from both reads cannot be seen and is the caller's to read in full.
- It refuses a session with no factor return for a factor the portfolio is exposed
  to, naming the factor, where it used to count the contribution as zero and fail
  later with a reconciliation error that did not say why.

## [0.8.0] - 2026-12-04

M10, fu's part: the factor lifecycle (ADR 0009 and ADR 0010, amendments). No computed
value changes: no existing model's hash moves (a test holds `us_equity_v1` version 1 to
its hash), and the golden outputs are unchanged.

- `fu factor add CODE --descriptor D[:W] ... [--from-module FILE]`: defines a research
  factor from library descriptors or a descriptor module outside the package. Declared
  inputs are checked against what `fu.data` reads and the lookback against the
  engine's 252 sessions; the module's sha256 is recorded. With `--from/--to` and a data
  source it computes the raw descriptors and the exposure (standardized on the ESTU, as
  in a new model version) into `descriptors.parquet` and `candidate.parquet`, ready for
  `fu factor evaluate`. It writes a factors-only registry file (status `research`):
  syncing it changes no model version.
- `fu model new --from NAME@VERSION|FILE --version V [--add FACTOR.json] [--remove CODE]
  [--set PARAM=VALUE]`: a draft model file (the full configuration, its hash, its
  predecessor) and its registry file. Refuses editing a version: the source's own
  version, a published output file, an unchanged configuration.
- `fu model publish FILE --yes`: marks a draft published (the owner's decision); a
  version using a research module is refused.
- `fu factor retire CODE --status deprecated|retired`: the registry change that
  soft-retires a factor. A factor of the production model is refused unless a
  replacement version without it is named, and then only deprecated. `--purge` refuses:
  the hard purge is fafnir's operator command.
- `fu index rebuild RUN ...`: rechains index levels from the runs' stored factor returns
  and reports any that differ (exit 4). A consistency check; it writes nothing.
- `--model-file` on `compute`, `backfill`, `run reproduce` and `registry export`; a
  model file is checked against its recorded hash on every use, and `--config` is
  refused beside it.
- `fu registry export` writes the model's status and each factor's status (a factor a
  draft adds is a `candidate`).
- `ModelConfig.descriptor_modules`: research modules a model uses, in its hash; left out
  of the configuration when empty.
- A command's result can no longer overwrite the JSON envelope's `status`; the planned
  command stubs are gone (every command ADR 0010 fixes is built).
- Skills: `.claude/skills/add-factor/` and `.claude/skills/retire-factor/`, with
  references. Runbooks: `docs/runbooks/` (add a factor, retire a factor, a new model
  version, reproduce a run).

## [0.7.0] - 2026-12-04

Fixes from the independent audit of the estimation code before the backfill (the M9
gate), and three methodology decisions the owner made on it. Computed values change: the
model hash changes (`DelistingRule.carry_sessions`,
`min_obs_per_imputation_parameter`), the diagnostics configuration's
hash changes (`bias_max_missing_weight`), and the run state's version is 2, so a state
directory written by 0.6.0 must be rebuilt.

- Fix (C1): an imputed delisting return that lands after its security has left the
  coverage universe now meets the security's last covered row, carried in the run
  state for up to 252 sessions, and enters the regression, the specific returns and an
  exit row. Before, it was dropped without trace: the golden fixture's merger return for
  security 1007, and a -55% bankruptcy return whenever the terminal event was recorded
  after the delisting date or the delisting was dated more than about 22 sessions after
  the last trade. An unplaced return is now counted (`delisting_returns_unplaced`).
- Fix (C2): each fundamental field is aged by its own fiscal date. A stale item (total
  debt last reported in 2014, a dividend no longer paid) was used whenever another item
  of its kind was current. Leverage, dividend yield and profitability are affected.
- Fix (M1): the industry constraint eliminates the largest industry by cap share, not
  the last present one, and the condition number reported is the unit-diagonal scaled
  one. Relabelling industries no longer changes factor returns (1.8e-9 before) or the
  condition number (2.4e9 against 9.3e4 before).
- Fix: a style whose imputation cannot be fitted on a date is marked absent that date,
  never left half-filled.
- Decided by the owner (minor 1): imputation needs at least
  `min_obs_per_imputation_parameter` (10) observed ESTU values per parameter, the Size
  slope plus one level per industry present among them; below that the style is absent
  that date. A new model parameter, so the model hash changes. The golden fixture sits
  exactly at the floor and does not move.
- Fix (minor 5): attribution's reconciliation is enforced. Each day is held to the
  bound the float32 exposures' rounding implies and the linked total to 1e-8 beyond it;
  a break raises `fu.analysis.ReconciliationError`. The reconciliation block reports
  `daily_rounding_bound`.
- `constraint_residual` derives the industries' shares from the regression weights; an
  independent KKT solve now tests the estimator (minor 4). ADR 0003's exit-day wording
  matches the code (minor 6).
- Decided by the owner (minor 3): own-history specific risk requires the decayed weight
  of 63 recent sessions, not 63 returns at any age.
- Decided by the owner (minor 2): the bias test portfolios are the previous close's ESTU
  with the previous close's weights, imputed delisting returns included; a member with
  no usable return adds nothing, and a session where such weight exceeds 5% is skipped
  and counted. New diagnostics: `bias_z_<portfolio>` per session,
  `bias_missing_weight_max_<portfolio>` and `bias_sessions_skipped_<portfolio>`.

## [0.6.0] - 2026-12-04

fafnir's manifest contract version 2, and portfolio exposures in the analysis library.
Artifacts change: the exposure file gains a column.

- fu writes `contract_version` 2 (fafnir 3.20.0, fafnir ADR 0026 amendment). Every
  exposure file carries `market_cap`, the cap the row's exposures were standardized
  with, on every ESTU row, so fafnir's loader can check the cap-weighted mean of each
  style. The vendored manifest schema and the example manifest and registry are
  fafnir's v2 files; the registry schema is unchanged. The example model's hash is now
  `0001f1cc…`, and fu reproduces it.
- Tests: `market_cap` on every ESTU row and the cap-weighted mean of each style, from
  the file alone, within 1e-6; the `imputed` bit order (bit i = the i-th style in
  position order) checked against the descriptors.
- `fu.analysis.portfolio_exposures(holdings, exposures, styles, industry_codes, *,
  benchmark=None, dates=None, context=None, first_observed=None)`: a portfolio's
  exposure to the market, every industry and every style on each date, with the
  benchmark's and the active exposure, coverage, imputed weight, and every held name
  with no exposure. Weights are not renormalised; the covered-basis figure is reported
  beside it. For alpha-tango's factor exposure report (ADR 0008: the math lives here).

## [0.5.0] - 2026-12-04

Diagnostics and the analysis library (roadmap milestone M8).

- `fu.diagnostics.regression`, the generic layer (nothing imported from fu): variance
  inflation, the condition number, Koenker's Breusch-Pagan, Ljung-Box, autocorrelation,
  leverage and Cook's distance, weighted or not.
- `fu.diagnostics.factor`: ADR 0008's catalogue, computed in every run and written to
  `diagnostic.parquet` as summaries per date and per run (exposures, the regression,
  factor returns, index consistency, and ADR 0007's bias statistics for the factors and
  two test portfolios). Thresholds are a versioned diagnostics configuration: outside
  the model's hash, recorded in the manifest as a `fu_diagnostics` input and part of the
  run id. Every diagnostic row now has a `breached` value (rows written before had none).
- `fu diagnose <artifact> [--report PATH] [--diagnostics FILE]`: breaches as JSON, a
  Markdown report, exit 5 on a breach. `fu compute`, `fu backfill` take `--diagnostics`;
  `fu run reproduce` re-uses the configuration the original recorded.
- `fu.analysis`: performance attribution (factor, specific and unattributed parts,
  linked by Carino's method, exact), risk decomposition (by factor and by security,
  adding to the total variance) and candidate-factor evaluation (residualized against
  the model; IC and rank IC by horizon, quantile spread, return net of the model,
  incremental R-squared, VIF, turnover). `fu factor evaluate` runs the last against an
  artifact. `fu.artifacts.reader` reads an artifact back for them.
- The run's computed values are unchanged; its diagnostic rows and run ids are new, so
  this is a minor release.

## [0.4.0] - 2026-12-03

The ESTU's domestic test is point in time (roadmap milestone M4b; the owner's option 2
on the estimation-universe look-ahead, ADR 0003 amendment). Computed values change.

- The ESTU's domicile test reads each security's SEC filer status on the review date
  from EDGAR form types: the 10-K/10-Q family is a domestic filer, the 20-F/40-F/6-K
  family a foreign private issuer, an amendment counts as its form, a day with both
  families changes nothing, and a security with neither yet is not a domestic filer.
  The vendor category, still read as of today, keeps only the instrument type
  (`EstuRule.common_stock_categories`: common stock of any domicile prefix, never an
  ADR). The model hash changes.
- `fu.data` reads fafnir's `panel_filings` (its contract is in the ADR amendment);
  `DukSource` needs fafnir 3.20.0 or later.
- The leakage test adds filings dated after the cut; the golden fixture gains
  `filings.parquet` with planted filer histories and its expected exposures are
  regenerated.
- `scripts/measure_estu_attributes.py`: the M9 pilot gate's measurement of what the
  current-state attributes change.

Fixes from fafnir's loader (M6), which loaded fu's artifacts and found:

- A diagnostic row with no threshold wrote `breached` as null; fafnir's
  `factor.diagnostic.breached` is NOT NULL. It is now false.
- The golden fixture treated every weekday as a session, Good Friday (2020-04-10) and
  Memorial Day (2020-05-25) among them, and fafnir refused those dates. It is drawn on
  the same weekday grid with the same seeds and keeps only NYSE sessions
  (`scripts/nyse_sessions.py`, a port of fafnir's calendar rules); a closed day's move
  folds into the next session's return. Expected exposures are regenerated. A test
  holds the fixture to the NYSE calendar, and the month-end daily-runs test no longer
  runs on Memorial Day. `scripts/time_exposures.py` uses the same calendar.
- `config.artifact` now names every style's transformed-value rule in
  `transformed_rule` (`stored`, `equal` or `recovered`), not only the stored ones; the
  model hash changes again.
- `fu compute` published its artifact and then failed when a different state was
  already stored for the run's end date. The state is now staged and checked before
  anything is published (`fu.state.stage`, `commit`, `discard`).

## [0.3.0] - 2026-12-03

The estimation engine, the risk model and run artifacts (roadmap milestone M5). fu now
computes a model end to end and publishes it in fafnir's artifact contract.

- `fu.estimation`: one day's constrained WLS (weights the square root of cap, the
  cap-weighted industry returns summing to zero), factor returns with standard errors
  and t-statistics, regression statistics, pure-factor portfolio weights and specific
  returns; absent factors reported, never zero; a data-error screen.
- `fu.risk`: EWMA factor covariance over complete sessions (half-life 126, from 252
  sessions) and EWMA specific risk (half-life 84, from 63 returns) with a flagged
  structural fallback. `fu.indices`: pure-factor index levels from 100.
- `fu.run`, `fu.state`, `fu.reproduce`, `fu.artifacts.writer`: a run publishes one
  artifact (descriptor and exposure datasets, the five small files, the manifest) and
  stores the state the next run starts from; the run id is derived from the inputs, so
  a repeated run publishes nothing new.
- Commands: `fu compute`, `fu backfill` (resumable), `fu run reproduce` (exit 6 on a
  mismatch) and `fu registry export`.
- The model configuration gains the estimation and risk parameters, a version label,
  and the exposure files' storage rule: a transformed column only for the orthogonalized
  styles, the others recovered from the final value and the date's re-standardization
  constants in `diagnostic.parquet`.
- Tests: synthetic recovery, the estimation invariants, the risk model against hand
  EWMAs, the artifact contract, chunked and daily runs equal to one run, point-in-time
  leakage end to end, reproduction, and recovery of every transformed exposure by the
  storage rule. `scripts/time_run.py` times a synthetic year and sizes its artifact.

## [0.2.0] - 2026-12-03

The exposure engine (roadmap milestone M4). fu computes raw descriptors and the 14 v1
style exposures, industries and the estimation universe from fafnir's bulk reads. It
does not yet estimate factor returns or write run artifacts (M5).

- `fu.data`: the reads behind one interface. `DukSource` calls fafnir's bulk panel reads
  (fafnir 3.18.0 or later, installed beside fu on the host); `FixtureSource` serves the
  same tables from Parquet for tests. Each read's columns are checked against the
  contract and its lineage block kept.
- `fu.fundamentals`: statement values as known on each date, from the version with the
  latest knowledge date on or before it; TTM flows, latest and year-ago stocks, and
  five-year growth, with share counts put in one share terms across splits.
- `fu.industries`: SIC codes as of each date, through a Fama-French map file to model
  industries; `build_industry_map` merges thin industries into named neighbours.
- `fu.universe`: the coverage universe, the monthly ESTU with its size hysteresis
  carried between runs, and delisting returns by reason and venue, on the session the
  delisting is known.
- `fu.descriptors`: a registry of descriptors, each declaring inputs and lookback, and
  the v1 set (ADR 0005 and its amendment).
- `fu.exposures`: winsorize, standardize, combine, orthogonalize, impute and
  re-standardize, one date at a time; `build_exposures` runs a month per chunk.
- The golden fixture (48 securities, 60 output sessions) with its expected exposures,
  and tests for the ESTU moments, orthogonality, point-in-time leakage, chunking,
  descriptors checked by hand, delisting returns and the industry maps.
- `scripts/compare_fundamental_panel.py` (fu against fafnir's screening panel) and
  `scripts/time_exposures.py` (one synthetic year, timed).

## [0.1.0] - 2026-12-02

The scaffold (roadmap milestone M1). Nothing is computed yet.

- The `fu` package and command, installable with pip on Linux, Python 3.11 or later.
- `fu --version`, and `--format json` output with the exit-code table of ADR 0010.
- `fu manifest validate`: checks a run manifest against the artifact contract
  (contract version 1) that fafnir's factor loader reads. The schema, and the
  registry-file schema beside it, are copies of fafnir's authoritative files.
- `fu.artifacts.config_hash`: the hash that identifies a model version to fafnir,
  taken over the model document (configuration plus factor list).
- The command surface of ADR 0010 (`compute`, `backfill`, `diagnose`, `factor`,
  `model`, `index`, `run`) is present and reports the milestone that delivers each
  command; none of them does anything yet.
- Every module of the planned layout exists; unbuilt functions raise
  `NotImplementedError` naming their milestone.
- Release automation: one version literal, `make bump`, a version gate in CI, and a
  tag and GitHub release on merge to `main`.
- The model hash writes a number with an integral value as an integer, so `5.0`
  and `5` are one number with one hash; a factor's absent or null optional fields
  hash as their defaults; the manifest's `summary` refuses unknown keys.
