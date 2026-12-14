# fu test strategy

Status: planning document, 2026-12-02. It covers fu's tests. The tests for the loader,
the store and the duk factor API belong to fafnir and are described in the project's
test strategy there. Requirement served: R12, "tests are designed thoughtfully, not
excessively".

## Principle

Test the things that can silently produce a wrong number. A crash announces itself; a
factor return that is plausible and wrong does not. Skip tests that only restate the
code.

## The tests fu writes

### 1. Synthetic recovery (the centrepiece)

Simulate a market where the truth is known: draw exposures, choose factor returns, add
noise with a chosen specific volatility, and build security returns from the model
equation. Run fu's estimation on the simulated returns and check that it recovers the
chosen factor returns within a tolerance derived from the noise level and the number of
securities.

This one test exercises the constraint, the weighting, the timing convention (exposures
at `t-1`, returns at `t`) and the solver together. A sign error, an off-by-one-day join
or a mis-specified constraint each makes it fail. Variants: with an industry too thin to
estimate, with missing exposures that must be imputed, and with a deliberately planted
one-day misalignment that the test must detect.

### 2. Invariants

Properties that must hold on every date, checked on the golden fixture and on synthetic
data:

- **Standardization moments**: for each style, ESTU cap-weighted mean 0 and
  equal-weighted standard deviation 1, to tolerance.
- **The industry constraint**: cap-weighted industry factor returns sum to zero.
- **Pure-factor portfolios**: each has exposure 1 to its own style factor and 0 to every
  other style.
- **Index consistency**: each index level equals the previous level times one plus the
  factor return.
- **Return identity**: for every ESTU security, fitted factor part plus specific return
  equals the return.
- **Orthogonality**: an orthogonalized style has zero weighted correlation with the
  styles it was orthogonalized on.
- **Covariance**: symmetric and positive semi-definite.
- **Reconciliation**: attribution contributions sum to the total return, and factor plus
  specific variance sums to total variance.

### 3. Point-in-time leakage

Build inputs, compute outputs up to day `t`. Then alter every input dated after `t`
(prices, statements with later knowledge dates, classification changes, SEC filings, delistings) and
recompute. Outputs for `t` and earlier must be identical. A second form perturbs a
statement's values while keeping its knowledge date after `t`, which catches a join on
period-end date instead of knowledge date.

Every descriptor is held to it: v1's through the golden rows, any other descriptor in
`fu.descriptors` automatically (`tests/test_lifecycle.py` appends each as a style), and a
research descriptor by the test its add-factor change writes, on the same perturbation.

**Indicators** ([ADR 0011](adr/0011-indicator-diagnostics-in-two-layers.md), decision
14). The golden fixture holds a synthetic indicator panel with vintages, back history
dated by a lag rule, and a same-day release. Every indicator read fu makes (real time on
the session and month-end grids, as of each month's last session and the sessions
around the cut, every transform, strict and with `lag_rule` values included) is
computed before and after each of four perturbations: new observations after the cut;
a revision of a pre-cut observation published after it; a value published on the cut
date itself; and `lag_rule` values in their window before `realtime_start`. Every read
as of the cut must be unchanged bit for bit, and later ones must move. A read that
includes `lag_rule` values may move as of the cut only on rows it marks
`dated_by_rule`. Two mutations show the test has teeth: the next-session rule applied a
session early, and a change taken across vintages (its base read in a later vintage
than its value). Each fails the test, and each is refused first by the read's own check
(a value known on or after the session it is used for). The check lives in
`tests/indicator_support.py`.

**The macro diagnostics and factor returns** (ADR 0011, amendment for EI-7.5 and 7.6;
`tests/test_macro.py`). On the long synthetic fixture of `tests/macro_support.py`, which
carries the golden panel's three series shapes under the same codes so the same four
perturbations apply, every `fu macro` result is computed to the cut and to the end, before
and after each perturbation, and after a fifth: the factor returns dated after the cut
changed and the last sessions removed. The commands covered are `macro series` (real time
and as of a date), `macro betas` (strict, and with `lag_rule` values included),
`macro predict` and `macro premia` on a rule. Every output computed to the cut must be
unchanged bit for bit (a run with `--include-lag-rule` may move only where its rows'
`dated_by_rule_share` is above zero, and is marked so); inside a run past the cut, the
rolling betas dated on or before it and every out-of-sample forecast made on or before it
(the forecast and its benchmark; the outcome it is scored against once its months are
over) must be unchanged; and something after the cut must move. Two reads are left out
because they are hindsight by design and labelled so: `latest` (the revised side of
`--compare-revised`) and the NBER labels (`--nber`, ex post). The out-of-sample walk has
its own leakage-style test with a mutation (`tests/test_diagnostics_macro.py`): every pair
realized after `t` and every indicator value after `t` changed leaves each forecast made
at or before `t` unchanged, and a forecaster that uses one pair too many fails the same
check.

The regime runs (ADR 0012, decision 22; `tests/test_regime_run.py`) are held to the
same four forms on a synthetic composite of their own (`tests/regime_support.py`): new
months and their values after `T`, a revision of an earlier month published after `T`, a
value published on `T` itself, and a `lag_rule` revision dated before `T` that is
ordinary only after it. The run as of `T` must be unchanged bit for bit (its two files,
its input record and its run id), each perturbation must move a run a year later, and
the run must equal a run on the vintages known before `T` alone. A month that rests on a
`lag_rule` value not yet published at `T` is refused; a research run may include it and
is marked. Flipping every `USREC` label changes no artifact byte, and no run reads it.

### 4. Golden end-to-end

One frozen fixture, about 50 securities by 60 days, committed to the repository with its
expected outputs. The full pipeline runs on it in CI and must match. It is the detector
for unintended output changes: a change that moves the golden values is, by definition,
a change that needs a new model version. The fixture is small enough to review by eye
and is generated by a committed script from fixed seeds.

### 5. Artifact and manifest contract

A run artifact written by fu is validated against the contract: files present, schemas
as declared, checksums match, row counts match, every read's lineage block recorded.
fafnir's loader tests the same contract from its side, so a change by either repository
alone fails a test.

### 6. Reproduction

`fu run reproduce` on the fixture's manifest matches the original within the stated
tolerance. Run twice, a command writes identical artifacts.

### 7. Descriptor cross-check

Fundamental descriptors computed by fu agree with the warehouse's independently computed
screening panel at sampled month-ends, within a tolerance, for a recorded sample. This
runs against a small recorded extract, not the live warehouse.

### 8. Interface

One test per CLI command for its JSON shape and exit codes. The lifecycle commands
(`tests/test_lifecycle.py`) are tested for what could silently change a number: a
research factor moving the production hash or another style's exposure, a predecessor
model file rewritten, a published version edited, a factor retired out of production,
an index level that no longer follows its factor returns. One test that the generic
diagnostics layers, `fu.diagnostics.regression` and `fu.diagnostics.timeseries`, import
nothing else from fu (shown to fail on an import of fu), one that no module under `src/`
imports statsmodels, and one that only `fu.data` imports duk.
The indicator read (`tests/test_indicators.py`) is tested for what could
silently change a number: a read with no stated mode, a value used on the session it was
known, a `dated_by_rule` value in a read that did not ask for one, a lineage block that
does not answer the request or withholds a series, a column missing or retyped, and a
fafnir too old for the read (which must not stop the factor pipeline). `DukSource` is
exercised through a stand-in for duk; where duk is installed, fu's column contract is
compared with duk's own, and CI, which has no fafnir, skips that one test.
The `fu macro` commands (`tests/test_macro.py`) are tested for their JSON shape, the
files they write, exit codes 0, 2 and 3 and the planned `--regime-artifact` (exit 1,
`not_implemented`); for what could silently change a number: a recession label used as a
regressor, a transform not stated, a strict gap read as if it were data, factor returns
from two model versions or from overlapping runs, a factor-return read that is not the
one asked for, a fafnir too old for it; and for identical bytes from the same inputs and
seed.

### 9. Reference values for statistical procedures

A statistical procedure is checked against a number computed somewhere else, never
against its own output (`tests/test_diagnostics_timeseries.py`, ADR 0011):

- **Published values**: a paper's table or worked example (MacKinnon's critical values,
  KPSS's Table 1, Bai and Perron's critical values and the real-rate break dates,
  Benjamini and Hochberg's example, Brown, Durbin and Evans's boundary levels).
- **Another program's output**, recorded with its source: Stata, R and gretl values on
  statsmodels' bundled macro data, and the robust Bai-Perron statistics mbreaks prints
  for the real rate in its vignette (Perron's code's output; Bai and Perron's 2003a
  published robust table is not yet compared, ADR 0011, amendment for #25).
- **statsmodels**, a test-only dependency (Gate B, 2026-12-06), as an independent
  implementation of HAC errors, ADF, KPSS, Granger, Benjamini-Hochberg and CUSUM, and
  of the pieces of the robust Bai-Perron's long-run covariance it covers (the
  kernel-weighted autocovariances given the weights, the AR(1) and VAR(1) fits).
- **The formula written out** in the test, in loops, from the paper, where neither
  exists (Hodrick, Diebold-Mariano, the Romano-Wolf step-down, every admissible
  partition for Bai-Perron's dynamic programme, the robust Bai-Perron's Wald
  statistic).
- **Seeded simulations with a known truth**: a planted effect found among nulls, a
  null rejected no more often than a binomial bound on its level allows, a bias
  removed. Each is small (a few hundred samples) and seeded, so the file runs in
  seconds (the robust Bai-Perron's size check, about ten) and gives the same answer
  every time.

A published reference dataset may sit in a test when a published result is reproduced
from it: the U.S. real interest rate of Garcia and Perron (1996), as distributed with the
R package mbreaks (`data/real.csv`, its MD5 checked against the package's own list), and
statsmodels' bundled macro data. They are public research data, not vendor or warehouse
data, and are the one exception to "fixtures are synthetic", accepted by the owner on
2026-12-09 (ADR 0011). A fixture standing for warehouse data is still synthetic.

When a reference does not match, the test records why (Stata's single-precision data,
for one) rather than widening a tolerance until it passes. A seeded procedure is run
twice with the same seed and must give identical results, and with another seed must
not.

## What fu does not write

- Tests of trivial wrappers and getters.
- Mock-heavy tests of duk or database internals. fu tests against fixture panels at the
  `fu.data` boundary.
- Snapshots of large outputs. The golden fixture is deliberately tiny.
- Tests that chase a coverage percentage.
- The same check at several layers.
- Snapshot tests of report wording.

## Budget

The CI suite finishes in a few minutes. Anything slower (the one-year pilot, a full
backfill) is a measured run recorded against the
[performance budgets](performance-budgets.md), not a CI test.

## Beyond CI

Before the full backfill, an independent reviewer audits the estimation code against the
methodology and the point-in-time rules. After it, the factor returns for Size, Value and
Momentum are correlated with the public Kenneth French series as a check of direction,
not a target, and the full-history diagnostics are reviewed with the owner.
