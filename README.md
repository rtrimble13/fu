# fu

fu is a factor-modeling utility for the [fafnir](https://github.com/rtrimble13/fafnir)
market-data warehouse. It computes, for US equities and reproducibly from point-in-time
data:

- **factor exposures**: each security's standardized score on market, industry and style
  factors;
- **factor returns**: estimated each trading day by a cross-sectional regression
  (a Barra-style model);
- **specific returns** and a simple **risk model** (factor covariance and specific risk);
- **factor-mimicking index levels**.

It also holds the model's diagnostics, the analysis library (attribution, risk
decomposition, portfolio exposures, candidate factors), the macro diagnostics that relate
economic indicators to factor returns, and a business-cycle regime model.

fu reads the warehouse only through fafnir's `duk` utility and writes its results as
self-describing files, which fafnir loads, stores and serves.

## Status

The model is `us_equity_v1`: a market factor, 26 industries and 14 styles, daily from
January 1999. Its current published version is 4. [`CLAUDE.md`](CLAUDE.md#status) lists
what is built and which release brought it, and [`ROADMAP.md`](ROADMAP.md) what is left.

| Document | What it is |
|---|---|
| [`docs/guides/`](docs/guides/README.md) | How to run the model, read its diagnostics and analyse a portfolio, with examples |
| [`docs/methodology.md`](docs/methodology.md) | What each number means and how it is computed |
| [`docs/runbooks/`](docs/runbooks/) | Adding and retiring a factor, a new model version, reproducing a run |
| [`docs/`](docs/README.md) | Everything else: decisions (ADRs), test strategy, budgets |
| [`ROADMAP.md`](ROADMAP.md) | Milestones, exit criteria and dependencies on other repositories |
| [`CHANGELOG.md`](CHANGELOG.md) | What each release changed |
| [`CLAUDE.md`](CLAUDE.md) | The working agreement for agents |

fu is one repository in a larger project. The project's master roadmap lives in fafnir:
[`doc/plans/operation-fafnir-master-roadmap.md`](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md).

## Install

Linux, Python 3.11 or later.

To use it, from a checkout (installs into `/opt/fu` and links `fu` into
`/usr/local/bin`; set `PREFIX` and `LINK_DIR` to change either):

```bash
scripts/install.sh
```

Or with pip, into an environment of your own:

```bash
pip install git+https://github.com/rtrimble13/fu
```

To develop it:

```bash
scripts/bootstrap.sh
```

```bash
make check
```

## Use

Compute a run from the golden fixture, 50 made-up securities, which needs no warehouse:

```bash
W=$(mktemp -d)
G=tests/fixtures/golden
echo '{"start_date": "2020-03-25"}' > $W/my-model.json
fu --format json compute --fixture $G \
    --sic-map $G/siccodes_synthetic.txt --industry-map $G/industry_map_synthetic.csv \
    --config $W/my-model.json --from 2020-03-25 --to 2020-06-16 --run-type research \
    --out $W/runs --state-dir $W/state --allow-dirty
```

`my-model.json` sets the model's start to the fixture's first date, so the run needs no
stored state. Then check the run's manifest against the contract fafnir's loader reads,
and report its diagnostics:

```bash
fu manifest validate $W/runs/*/manifest.json
fu diagnose $W/runs/* --report $W/diagnostics.md  # exits 5
```

`fu diagnose` exits 5 when a threshold is breached; on a 50-name fixture some are, as
they should be. The [guides](docs/guides/README.md) go on from here.

Every command takes `--format json` before the command name and then prints one JSON
object. `fu --help` lists them:

| Command | What it does |
|---|---|
| `fu compute`, `fu backfill` | compute a range of dates; a long history in resumable chunks |
| `fu run reproduce`, `fu index rebuild` | recompute a run and compare; check index levels against returns |
| `fu diagnose` | report a run's diagnostics and breaches |
| `fu manifest validate`, `fu registry export` | the files exchanged with fafnir |
| `fu factor add`, `evaluate`, `retire` | the factor library |
| `fu model new`, `publish` | model versions |
| `fu industries census`, `build` | the industry map |
| `fu macro series`, `betas`, `predict`, `premia` | economic indicators against factor returns |
| `fu regime new`, `publish`, `compute`, `backfill`, `evaluate` | the business-cycle regime model |

Exit status: `0` ok; `1` unexpected error; `2` usage; `3` input unavailable or invalid;
`4` output invariant failed; `5` diagnostic threshold breached; `6` reproduction
mismatch.

## Releases

Every version that reaches `main` is a release: a pull request that changes what ships
raises the version with `make bump BUMP=patch|minor|major`, and merging it publishes the
tag and the GitHub release. See [ADR 0001](docs/adr/0001-standalone-python-package.md).

## License

See [`LICENSE`](LICENSE).
