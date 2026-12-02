# fu

fu is a factor-modeling utility for the [fafnir](https://github.com/rtrimble13/fafnir)
market-data warehouse. It will compute, for US equities and reproducibly from
point-in-time data:

- **factor exposures**: each security's standardized score on market, industry and style
  factors;
- **factor returns**: estimated each trading day by a cross-sectional regression
  (a Barra-style model);
- **specific returns** and a simple **risk model** (factor covariance and specific risk);
- **factor-mimicking index levels**.

fu reads the warehouse only through fafnir's `duk` utility and writes its results as
self-describing files, which fafnir loads, stores and serves.

## Status

**Scaffold (milestone M1). Nothing is computed yet.** The package installs, the command
line exists, and the contract for fu's output files is in place and tested. The commands
that compute anything report the milestone that will deliver them; none pretends to work.

| Document | What it is |
|---|---|
| [`ROADMAP.md`](ROADMAP.md) | Milestones, exit criteria and dependencies on other repositories |
| [`docs/`](docs/README.md) | Decisions (ADRs), methodology outline, test strategy, budgets |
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

```bash
fu --version
```

Check a run manifest against the artifact contract that fafnir's loader reads:

```bash
fu manifest validate tests/fixtures/manifest_valid.json
```

Every command takes `--format json` before the command name and then prints one JSON
object:

```bash
fu --format json manifest validate tests/fixtures/manifest_valid.json
```

Exit status: `0` ok; `1` unexpected error, or a command that is not built yet; `2`
usage; `3` input unavailable or invalid; `4` output invariant failed; `5` diagnostic
threshold breached; `6` reproduction mismatch.

The remaining commands (`fu compute`, `fu backfill`, `fu diagnose`, `fu factor ...`,
`fu model new`, `fu index rebuild`, `fu run reproduce`) are defined by
[ADR 0010](docs/adr/0010-agent-operability.md) and arrive with their milestones.

## Releases

Every version that reaches `main` is a release: a pull request that changes what ships
raises the version with `make bump BUMP=patch|minor|major`, and merging it publishes the
tag and the GitHub release. See [ADR 0001](docs/adr/0001-standalone-python-package.md).

## License

See [`LICENSE`](LICENSE).
