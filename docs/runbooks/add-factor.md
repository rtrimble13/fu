# Runbook: add a factor

For a person. An agent follows the same steps under the rules of
[`.claude/skills/add-factor/SKILL.md`](../../.claude/skills/add-factor/SKILL.md).
Decisions: ADRs 0005, 0008, 0009 (and its amendment), 0010.

A factor enters the **library** first (status `research`), which touches no model.
It reaches a **model** only through a new model version
([new-model-version.md](new-model-version.md)), which you decide to publish.

## 1. Specify

Fill in [the specification](../../.claude/skills/add-factor/references/factor-spec.md):
formula, descriptors and weights, inputs, lookback (at most 252 sessions), timing,
expected sign, overlaps. Inputs are limited to what `fu.data` reads:

```bash
python -c "from fu.library import KNOWN_INPUTS; print(sorted(KNOWN_INPUTS))"
```

## 2. Write the descriptor as research

A Python file outside the package registering the descriptor. The example is
`tests/fixtures/research/medium_term_trend.py`:

```python
from fu.descriptors import Context, descriptor


@descriptor("medium_term_trend", ("prices.total_return",), 84)
def medium_term_trend(ctx: Context) -> np.ndarray:
    # one value per output row and security, from rows up to the output row
    ...
```

## 3. Test it

Beside the code, in `tests/`: one value worked by hand from the golden fixture, the
leakage test (the factor's values up to a cut do not move when every input after the
cut does), and the edges. The examples are in `tests/test_lifecycle.py`. Then:

```bash
make check
```

## 4. Define it, compute its history

```bash
fu --format json factor add medium_term_trend --descriptor medium_term_trend \
   --from-module research/medium_term_trend.py --out research/medium_term_trend \
   --from 2019-01-02 --to 2020-12-31 --dsn "$DSN" \
   --sic-map maps/siccodes49.txt --industry-map maps/industry_map.csv
```

`--dry-run` first checks and computes without writing. The directory receives:

| File | What it is |
|---|---|
| `factor.json` | the definition: descriptors, weights, the module's file name and sha256 |
| `medium_term_trend.py` | a copy of the module (the sha256 in `factor.json` is its) |
| `registry.json` | a factors-only registry file, the factor at status `research` |
| `descriptors.parquet` | the raw descriptors: `date`, `security_id`, `in_estu`, `cap`, one column each |
| `candidate.parquet` | the exposure, standardized on the ESTU as a style would be: `date`, `security_id`, `value` |

The exposure is exactly what the factor would have inside a new model version: adding a
style moves no other style (a test holds this).

## 5. Evaluate it

Against a run of the production model over the same dates:

```bash
fu --format json factor evaluate --candidate research/medium_term_trend/candidate.parquet \
   --artifact RUN_DIR --report research/medium_term_trend/evaluation.md
```

Read the report: the IC and rank IC by horizon, the quantile spread, the return net of
the model, the incremental R², the variance inflation and correlation with each style,
the turnover, and the limitations.

## 6. Write it up

An ADR from [the template](../../.claude/skills/add-factor/references/adr-template.md)
and a pull request with the specification, code, tests and report. No model changes.

## 7. Promote it (your decision)

1. Move the descriptor into `src/fu/descriptors.py` in a release (`make bump
   BUMP=minor`). The golden test does not move; the leakage test holds the new
   descriptor automatically.
2. Define the factor again from the library: `fu factor add medium_term_trend
   --descriptor medium_term_trend --out factors/medium_term_trend` (no `--from-module`).
3. Make the new version: [new-model-version.md](new-model-version.md) with
   `--add factors/medium_term_trend/factor.json`.

A model version that uses a research module cannot be published.

## 8. On the host

Registry sync, backfill, comparison, publication and promotion: see
[the host hand-off](../../.claude/skills/add-factor/references/host-handoff.md) and
fafnir's `fafnir-factors` skill. Every one of those commands has a dry run; run it first.
