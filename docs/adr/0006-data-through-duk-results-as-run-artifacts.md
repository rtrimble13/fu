# ADR 0006: Data comes in through duk; results go out as run artifacts

- Status: Accepted
- Date: 2026-12-02 (amended 2026-12-02, see the end)
- Related: [ADR 0003](0003-universe-and-point-in-time-rules.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md),
  [test strategy](../test-strategy.md); fafnir ADR 0009 (`mart` is the read seam), and the
  fafnir ADRs for bulk panel reads, the factor store and the factor loader (master
  roadmap milestones M2, M3, M6)
- R-IDs: R2, R5, R6, R11

## Context

fu needs large point-in-time panels from the fafnir warehouse and must deliver large
results back to it. The requirement behind both is lineage (R6): any stored value must be
traceable to the source rows, code version and configuration that produced it.

- `duk` is the warehouse's read utility and the one place its point-in-time rules are
  implemented. When this was decided, it read prices one security at a time, had no
  bulk panel read, and reported nothing about which loads its answers came from.
- fafnir's rule is that clients read only its `mart` schema, and only through `duk`.
- The warehouse host is small. Security-level factor data is stored there as Parquet
  files that fafnir owns, with small result tables in Postgres.

## Decision

### Reading

1. **fu reads the warehouse only through `duk`.** No SQL, no database driver, no
   knowledge of fafnir's tables. All of it sits in one module, `fu.data`.
2. **fu uses duk's bulk panel reads**, which fafnir adds for this purpose:
   prices, total returns, volume and market cap for all securities over a date range;
   every statement version with its `known_from` for a set of line items (fu performs
   the as-of join in memory); universe and lifecycle, including delisting reasons;
   classification as of dates; Treasury rates and the trading calendar.
3. **Every read returns a lineage block**: the source relations, the latest load
   identifier or load stamp behind the answer, and the as-of time. fu copies each block
   into the run manifest.
4. **Production runs use duk over a database connection on the host.** The HTTP API's
   30-second limit and JSON wire suit small research pulls, not a backfill.
5. A capability `duk` lacks is added to `duk`, in fafnir. It is not worked around in fu.

### Writing

6. **fu writes files, never the database.** It holds no write credentials. Each run
   writes a *run artifact*: a directory of Parquet files plus one manifest.
7. **The artifact contract.**

   | File | Contents |
   |---|---|
   | `descriptor/year=YYYY/*.parquet` | Model-independent. `security_id`, `date`, one float32 column per descriptor, knowledge-date columns for fundamental inputs |
   | `exposure/model=<name>.<version>/year=YYYY/*.parquet` (see the amendment) | `security_id`, `date`, transformed and neutralized exposure columns, industry code, `in_estu`, an imputed-values bitmask, regression weight, specific return, specific risk |
   | `factor_return.parquet` | Factor, date, return, standard error, t-statistic |
   | `regression_stat.parquet` | Date, observations, R-squared, adjusted R-squared, condition number |
   | `factor_covariance.parquet` | Date and the packed upper triangle of the covariance matrix |
   | `index_level.parquet` | Index, date, level, return |
   | `diagnostic.parquet` | Summary diagnostics by date |
   | `manifest.json` | See below |

   Security-level files are compressed with zstd and sorted by `security_id` then `date`.
8. **The manifest** carries: a `run_id`; the run type (daily, backfill or research); the
   model id and version; the date range; the fu version and git commit; the hash of the
   full model configuration; the lineage block of every read (the *input snapshot
   markers*); for every file its path, schema, row count and SHA-256 checksum; start and
   end times; and the host.
9. **fafnir's loader takes it from there.** It validates the manifest and schemas, stages
   the files, runs data-quality checks, and promotes the run in one atomic step keyed on
   `run_id`. Loading the same run twice changes nothing. fu's responsibility ends at a
   complete, self-describing artifact.
10. **The contract is versioned.** The manifest carries the field `contract_version` (value 1 for this layout), the name fafnir's loader reads (fafnir ADR 0026). A change to
    file layout or schema is a coordinated change in both repositories, with a contract
    test on each side.

### Reproducibility

11. `fu run reproduce <manifest>` re-runs a past run from its manifest against the same
    input snapshot. Outputs must match the original to within a stated tolerance:
    identical for flags, counts and identifiers, and within `1e-9` relative for floating
    values on the same library versions. A mismatch is a failure, not a warning.

## Consequences

- Point-in-time correctness is enforced in one place, `duk`, and recorded per run.
- fu can be developed and tested without database access, against fixture panels.
- The artifacts are an audit trail, and for security-level data they are also the stored
  copy, so nothing is held twice.
- fu's first real runs wait for fafnir's bulk reads (milestone M3).
- Reproducing a run exactly requires the same inputs. The warehouse's bitemporal
  fundamentals support that; prices have no knowledge-time axis, so a later correction
  to a price changes a re-run. The lineage block makes that visible: a re-run whose
  input markers differ from the manifest's reports the difference.

## Alternatives considered

- **Direct SQL from fu.** Fastest to build. It breaks fafnir's read seam and puts
  point-in-time logic in two places.
- **fu writes to the database through duk.** Fewer moving parts, but fu would need write
  credentials and there would be no staging gate and no artifact trail.
- **duk exports files that fu reads.** Unnecessary while fu is Python and can call duk as
  a library.

## Amendment 2026-12-02: fafnir's schemas are authoritative, and the model is named, not numbered

Written when fafnir's factor schema (master milestone M2) and fu's scaffold (M1) were
built side by side and their two drafts of the manifest were compared.

1. **fafnir's `doc/schemas/` is the authoritative contract.** The manifest schema
   (`factor-manifest.schema.json`, `contract_version` 1) and the registry-file schema
   (`factor-registry.schema.json`, `registry_version` 1) live in fafnir. fu vendors
   both, byte for byte, under `src/fu/artifacts/schema/`, and never edits its copies.
   A test records each copy's sha256, and both repositories validate the same example
   files. A change is made in fafnir first, under a new version number, then refreshed
   here.
2. **Field names are fafnir's.** In particular a lineage block is `read`, `args`,
   `relations`, `sources[]` (each with `relation`, `max_ingestion_run_id`,
   `latest_loaded_at`), `read_at` and `fafnir_version`; the code block is `fu_version`
   and `fu_git_sha`. Where decision 8 or 9 above describes these in other words, the
   schema governs.
3. **The manifest identifies the model by name, version and `config_hash`.** fu cannot
   know fafnir's `model_id`: that number exists only after fafnir has loaded the
   registry file. `model.model_id` is optional in the manifest, and the loader refuses
   one that names a different model.
4. **The exposure path segment is fu's own token, `model=<name>.<version>`**, for
   example `exposure/model=us_equity_v1.1/year=2026/...`
   (`fu.artifacts.model_path_token`). It only tells models apart inside one artifact.
   fafnir's loader resolves the model from the manifest and stores the files under its
   own `model_id`. This replaces `model=<model_id>` in decision 7. The validator
   requires that all exposure files of one artifact share one segment.
5. **`config_hash` is the hash of the model document, not of the configuration alone.**
   The document is the model family, the start date, the configuration and the factor
   list in position order (each factor's code, role, position, definition version,
   orthogonalization and descriptor weights), serialised as canonical JSON and hashed
   with sha256. A changed factor set is therefore a changed hash, which is what
   [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md) requires of a model
   version. The rule is stated in fafnir's `doc/operations.md` ("The model hash");
   `fu.artifacts.registry.config_hash` is the one place fu computes it, and a test
   reproduces the hash fafnir publishes for its example model.

R-IDs: R6, R9, R12.

### Later the same day: three weaknesses in the contract, closed

Reproducing the hash showed three places where the contract could fail silently.
All three were fixed in fafnir first and refreshed here.

1. **One spelling per number.** `5.0` and `5` used to hash differently, so a
   configuration that passed through a tool that drops or adds a trailing `.0`
   would have changed its model's identity. A number with an integral value is now
   written as an integer in the canonical form; any other number is written in its
   shortest form that reads back to the same value.
2. **Defaults are applied inside the hash.** A factor's `definition_version`,
   `orthogonalize_against` and `descriptor_weights` hash the same whether absent,
   null or spelled as their empty values, on both sides, and each side tests it.
3. **The manifest's `summary` is closed.** An unknown key is refused, so a
   misspelled count cannot pass unread.


## Amendment 2026-12-03: how fu gets duk

Written when the data layer was built (milestone M4). R-IDs: R5, R6.

duk ships inside the `fafnir` distribution, which is installed from its repository on
the host and is not on a package index. fu does not declare it as a dependency: that
would pull fafnir's database driver into every fu install and test run. It is a
runtime requirement on the host, `fafnir` 3.18.0 or later (the release with the bulk
panel reads), installed in the same environment. `fu.data.DukSource` checks the version
and refuses an older one with a message; nothing else in fu imports duk, and a test
holds it to that. Every test reads through `fu.data.FixtureSource`, which serves the
same tables from Parquet files in the reads' schemas.

## Amendment 2026-12-03: what building the run fixed

Recorded when M5 was built. Items 4 and 5 change what fafnir's loader (M6) must
accept and are listed for it.

1. **The state a run carries.** A day's regression needs the previous session's
   exposures, the ESTU review carries hysteresis, and the risk model and indices are
   recursive. A run that does not start on the model's first session therefore starts
   from the state the run before it stored as of the previous session: the ESTU review,
   that session's cross-section, the risk sums and the index levels. fu writes it under
   `--state-dir`, one immutable directory per model version and session, and records it
   in the next run's manifest as an input: a lineage block with `read` `fu_state`, the
   state's sha256 and the run that wrote it. A run without the state it needs refuses
   to start. `fu run reproduce` checks the state it starts from is the one the original
   read.
2. **The run id is derived**, a uuid5 of everything that determines the output: the
   model's hash, name and version, the run type and dates, the fu version and commit,
   the starting state, and every read's lineage apart from the time it was read. The
   same inputs give the same id and byte-identical files, so recomputing a published run
   publishes nothing new and fafnir's loader sees a run it already has.
3. **The code version.** A run records the full commit of the checkout fu runs from, or
   `FU_GIT_SHA` where there is none. A checkout with uncommitted changes is refused
   unless `--allow-dirty` (research only), because its commit would not describe the
   code that ran.
4. **The exposure file's columns** (for fafnir ADR 0024 §2 and the M6 loader):
   `security_id`, `date`; one column per style holding the *final* exposure, the one the
   regression used (orthogonalized, imputed and re-standardized); `<style>__transformed`
   for the styles the model orthogonalizes only (below); `industry_code` (the industry's
   factor code), `industry_carried_back`, `in_estu`, `imputed` (bitmask in style order),
   `total_return`, `return_imputed`, `regression_weight`, `specific_return`,
   `specific_risk`, `specific_risk_structural`, `covered` (false on an exit row, ADR 0002
   amendment), `run_id`. The descriptor file adds `estimated_fundamentals` beside
   `knowledge_date`. Exposures and descriptors are float32; returns, weights and risk
   are float64.

   **Which styles carry a transformed column, and what its absence means.** This
   applies the approved decision that the second exposure value is stored only where it
   differs (fafnir ADR 0024 §2), to the pipeline as built (ADR 0005, amendment):
   transformed exposure at step 4, final at step 7.

   - A style the model **orthogonalizes** carries `<style>__transformed`: its final
     exposure is a different variable. In v1, Residual Volatility and Nonlinear Size.
   - **Size** carries none: it is neither orthogonalized nor imputed, so its transformed
     exposure is its final exposure, exactly.
   - **Every other style** carries none, and its transformed exposure is recovered
     exactly (at the float32 precision exposures are stored in): on a row whose bit in
     `imputed` is clear, `transformed = final * scale + shift`; on a row whose bit is
     set, there is no transformed value (it was imputed). `shift` and `scale` are the
     date's step-7 re-standardization, written to `diagnostic.parquet` as rows with
     `scope` `exposure`, `name` `restandardize_shift` and `restandardize_scale`, and
     `factor_code` the style, one pair per style and date. Without imputation in the
     ESTU they are 0 and 1 to rounding; with it, they are what imputing moved.

   The rule is per model and recorded in its configuration, so in the registry file and
   the model hash: `config.artifact.transformed_stored_for` lists the styles that carry
   the column (`ModelConfig.transformed_stored`: those with `orthogonalize_against`), and
   `config.artifact.transformed_recovered_from` names the diagnostic rows. **fafnir's
   loader must assume** that an exposure file's transformed columns are exactly those
   listed, refuse a file that differs, keep the `restandardize_*` diagnostic rows
   whenever it keeps the exposure files, and, where it serves a transformed exposure
   for a style without the column (M7), apply the rule above. The rule is not "absent
   means equal to the final value": that holds for Size only, and a reader assuming it
   for the others would be off by the date's re-standardization.

   Measured on one synthetic year of 5,300 securities: 344 MB with a transformed
   column for all 14 styles; 257 MB under this rule (exposures 111.5 bytes per
   security-date, descriptors 73.8).
5. **The lineage block of a `fu_state` input** has `fafnir_version` `none`, one source
   with `relation` `fu_state`, and `sha256` and `produced_by_run_id` on that source.
6. **The month's last session.** The ESTU is reviewed on each month's last session, and
   the exposure engine knows a session is one only when its range reaches the month's
   last calendar day. A run ending on such a session (a Friday the 29th) reads the
   exchange calendar's next session and, if it falls in a later month, lets the engine's
   range run to the month's last day. No session lies in between, so no data usable at
   the run's sessions is added, and the calendar is published in advance. Without this,
   a daily run would skip the review a backfill makes. A test runs single days across a
   month-end review and requires them to equal one run.
7. **Equal within tolerance, not bit for bit, across chunkings.** The engine's rolling
   windows are differences of cumulative sums, so a run whose reads start on another
   date rounds differently (measured: up to 1e-12 relative on exposures). A backfill
   whose chunks match the engine's months equals one run exactly; day-by-day runs equal
   it within the reproduction tolerance.
8. **The registry file.** `fu registry export` writes the file `fafnir factor registry
   sync` reads, validated against the vendored registry schema: every factor of the
   model and the model with its hash, which is the hash every run's manifest names.

### Later the same day: what fafnir's loader found (M6)

Loading fu's artifacts into fafnir found four defects on fu's side, fixed in 0.4.0:

1. **`breached` is false where no threshold applies.** fu wrote it null on rows with no
   threshold; `factor.diagnostic.breached` is NOT NULL. A row with `threshold` null now
   has `breached` false.
2. **Every style's transformed-value rule is named.** Item 4's rule was declared only for
   the stored styles (`config.artifact.transformed_stored_for`), so Size's equality was
   implicit and a reader could not tell a missing declaration from "equal".
   `config.artifact.transformed_rule` now maps every style to `stored` (the file carries
   `<style>__transformed`), `equal` (Size, the imputation anchor: transformed is final)
   or `recovered` (`final * scale + shift` on non-imputed rows, from the
   `restandardize_*` diagnostic rows). The rule is derived from the predicates the
   pipeline branches on, so it cannot drift from what it does. `transformed_stored_for`
   stays, for fafnir's loader as built; fafnir's contract version 2 will require
   `transformed_rule`. The model hash changes.
3. **The golden fixture's sessions are NYSE sessions**, so its artifacts load.
4. **A run never publishes and then fails on its state.** The state is staged and
   checked against any stored state before the artifact is published.

Pending with fafnir's contract version 2: a `market_cap` column (float64, the cap the
regression weight is built from) in the exposure file, so fafnir can check the
cap-weighted mean of the standardized exposures. fu adds it when fafnir's schema has it.

## Amendment 2026-12-04: contract version 2 adopted

fafnir released contract version 2 in 3.20.0 (fafnir ADR 0026, amendment). From 0.6.0 fu
writes it:

1. `contract_version` is 2. The vendored schema accepts 1 and 2, so an artifact fu wrote
   before still validates.
2. Every exposure file carries `market_cap` (double): the cap the row's exposures were
   standardized with on its date. It is the very array `fu.exposures` weights the
   cap-weighted mean by, carried through, not recomputed. It is present on every ESTU
   row and null where fu holds no cap (exit rows). fafnir's loader checks the
   cap-weighted mean of each style over the ESTU against it (within 1e-4); fu's own test
   holds it to 1e-6.
3. The `imputed` mask's bit order is stated by the contract: bit i is the model's i-th
   style in position order, which is how fu has always written it. A test checks each
   bit against the descriptors.
4. `config.artifact.transformed_rule`, written since 0.4.0, is what the contract now
   requires, under the same name and values.

The vendored schemas and the example manifest and registry are fafnir's v2 files; the
example model's hash is `0001f1cc35eca239ca028e1ca6a2223c66be87c7a8de9ecfd514c3bbc3fe7016`
and `fu.artifacts.registry.config_hash` reproduces it.


## Amendment 2026-12-09: the indicator read

Written when the economic indicators were first read (EI-7.4, rtrimble13/fu#15;
[ADR 0011](0011-indicator-diagnostics-in-two-layers.md), decisions 8 to 12). R-IDs:
EI-R3, EI-R4, EI-R10.

1. **A new read, `fu.data` `indicators`,** on `DukSource` and `FixtureSource` (the
   protocol `IndicatorSource`, apart from the exposure engine's `Source`). `DukSource`
   calls fafnir's library read `duk.datasource.macro.panel_indicators` over the
   database connection, never a vendor mode (`duk -S fred|bls|bea` stores nothing and
   has no lineage). It returns the table, fafnir's lineage block unchanged, and a
   summary of the read's mode and provenance.
2. **The minimum fafnir for this read is 3.31.0** (`MIN_FAFNIR_INDICATORS`; the reads
   arrived in 3.26.0 and are served from 3.31.0). It is checked when the read is
   made, never when `DukSource` is constructed, so the factor pipeline keeps running on
   any fafnir from `MIN_FAFNIR` (3.20.0). A fafnir too old for it is exit 3.
3. **The column contract is checked on read**, as for every other read
   (`CONTRACT["indicators"]`): the value, its observation and period, `vintage_source`,
   `realtime_start`, `available_on`, `dated_by_rule`, `strict_gap`, `hindsight`,
   `label_basis`, the session and the transform. fafnir's decimal-text twins
   (`value_exact` and the others) are not required. The lineage block must answer the
   request: its `read`, `as_of`, `real_time`, grid and transform, and nothing
   `withheld`.
4. **The fixture holds vintages, not answers.** A read's answer depends on its date,
   grid and transform, so `indicator_vintages.parquet` holds every vintage (fafnir's
   `panel_indicator_vintages` read latest) and `indicator_series.parquet` the registry;
   `FixtureSource` computes `panel_indicators` from them by fafnir's rules
   (`mart.fn_indicator_transform`, migration 0058), on the sessions of
   `rates.parquet`. That computation is a test double: in production fafnir applies its
   rules once, and fu checks the answer.
5. **Not in a run manifest.** No factor run reads indicators. The macro commands
   (ADR 0011, decision 15) record each read's lineage block in their provenance file.

## Amendment 2026-12-22: the guards the audit before M9 asked for

Written after M9 step 3, the independent audit of 0.27.0 (fu#67), for the full
history's long, resumable run on the host. Findings R2-1, R2-5 and R2-6; 0.28.0. No
computed number and no model hash changes.

1. **A backfill refuses another configuration's history** (R2-1). The skip test of
   `fu backfill` compared nothing but the presence of a state and an artifact for a
   chunk's last session under `<name>.<version>`, so another configuration under the
   same name and version (the built-in `us_equity_v1@1` with other maps, or `--config`
   setting `name` and `version`) was reported `already_done` with the first
   configuration's runs. A stored state, or the artifact it names, whose `config_hash`
   is not this configuration's is now refused (exit 3). Item 1 of the 2026-12-03
   amendment ("a run without the state it needs refuses to start") holds for a skipped
   chunk as for a computed one. Whether the run that wrote a state covers the chunk
   (its `date_from` and run type) is still not compared: a history re-chunked between
   attempts reports the run that wrote each chunk's last state.
2. **A killed run's partial does not outlive it** (R2-5). The writer's partial is named
   by a random id, so the clean-up of "a crashed attempt at this run" never fired for a
   run killed without its handlers (SIGKILL, an OOM kill under `MemoryMax`), and each
   kill of a year chunk left about 300 MB. The writer now holds an exclusive `flock` on
   `.<run_id>.partial.lock` from before it creates its partial until it publishes or
   abandons it, and on start removes every `.run-*.partial` directory in its `--out`
   whose lock no live process holds, with the lock. The lock dies with the process, so
   a killed run's partial is removed by the next run, a running one's never. Nothing
   else in the directory is touched. A kill after an artifact's rename and before its
   state's commit can still leave a published artifact no report names (finding R2-5
   (b)); fafnir's loader takes one named artifact, never every directory in `--out`.
3. **`--allow-dirty` is for research runs only** (R2-6), as item 3 of the 2026-12-03
   amendment says. A `daily` or `backfill` run refuses it (exit 3): its manifest names
   a commit, and contract version 2 has no field to say the tree was dirty. A
   reproduction (`fu run reproduce`) may run dirty: it publishes nothing. `FU_GIT_SHA`
   names the commit only where fu does not run from a checkout; beside a checkout it
   must name the checkout's commit, and the checkout is held to the same rule, so the
   variable no longer skips the check. A dirtiness marker in the manifest is fafnir's
   contract to add (CLAUDE.md, invariant 10), not fu's.

## Amendment 2026-12-25: recomputing sessions already computed

Written after the full history of 2026-12-24 (fu#71). Prices in years already computed
were repaired while the run went on, and nothing in fu could compute those years again:
`fu backfill` skips a chunk whose state and artifact are stored, and the state store
holds one state per session. Built in 0.30.0. No computed number, run id or model hash
changes. R-IDs: R2, R6.

1. **`fu backfill --recompute` computes every chunk of its range again**, whatever is
   stored. It is for input data repaired after it was read. A run after a repair has its
   own run id, because the id covers every read's lineage (the 2026-12-03 amendment,
   item 2), so its artifact is a new one and fafnir's loader supersedes the earlier run
   date by date.
2. **The recomputed states are a new generation, beside the old one.** They go to
   `<state_dir>/<name>.<version>/gen-<n>/`, whose `generation.json` records its first
   session. States stay write-once within a generation, and no stored state or artifact
   is changed or removed. The states written before 0.30.0 are generation 1, where they
   are.
3. **One generation holds each session: the newest that starts on or before it.** A
   recompute from 2003 therefore starts from the first chain's 2002, and every state from
   2003 on is read from the recompute alone.
4. **A run never falls back to the chain being replaced.** Until the recompute reaches
   the session a later run starts from, that run is refused (exit 3), and the message says
   how far the recompute has got. This includes the nightly. The other choice, letting
   the night go on along the old chain, would extend a history known to be wrong without
   anyone seeing it.
5. **A generation exists once its first chunk is stored.** A recompute stopped before
   that leaves the old chain in use. One stopped later is resumed by the same command
   *without* `--recompute`: chunks the recompute has not reached are computed, though the
   replaced chain has them. Each `--recompute` starts another generation, so repairs made
   during a recompute are taken in by a second one, from the first session they touch.
6. **Refused:** a recompute where no state is stored on or after its first session, and
   one over another configuration's states (the 2026-12-22 amendment, item 1).
7. **A manifest names the state it started from by its place**, so a run of generation 2
   records `fu-state:<name>.<version>/gen-2/<date>`. The run id covers the state's
   sha256 and not this name. `fu run reproduce` finds the state by that sha256 in any
   generation, so a replaced run still reproduces.
8. **A run id published with other results is refused** (exit 3). If a repair does not
   move a read's lineage, the recompute has the earlier run's id, and the writer used to
   keep the earlier artifact and report it as this run's. The outputs' checksums are now
   compared.
9. **The report's rows gain `generation` and `computed_at`**, so an operator can see
   which skipped chunks were computed before a repair. fu does not decide that itself:
   `duk` gives a read's lineage only with the read, so asking whether a chunk's inputs
   have changed costs the reads of computing it. A lineage-only read would be added to
   `duk` first (decision 5).

An fu older than 0.30.0 does not know generations and would continue generation 1.
Do not deploy one over a state directory that holds a recompute.
