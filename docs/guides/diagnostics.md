# Reading diagnostics

Every run writes diagnostics about itself: how the exposures look, how well the
regression fits, and whether the risk forecasts were about right. Some have a threshold.
A **breach** is a value past its threshold. It is an alert to look, and does not stop
the run or its loading.

This guide continues from [Running the model](running.md) and uses its `$RUN`.

## List the breaches

```bash
fu --format json diagnose $RUN --report $W/diagnostics.md > $W/breaches.json  # exits 5
```

Exit 5 means at least one breach; 0 means none. The report is Markdown, with the
breaches first and the whole-run statistics after them. The 50-name fixture breaches
several thresholds, as it should: they are set for a market of thousands of stocks.

On the warehouse the same rows are read with `duk`:

```sh
duk factor diagnostics --date 2026-12-23 --breached --model us_equity_v1@4
```

## Is it a defect or a market day?

Start with the name of the statistic.

| Statistic | What it measures | A breach means |
|---|---|---|
| `constraint_residual`, `pure_factor_max_error`, `index_consistency_max_error` | whether the estimation's own algebra holds | **a defect in fu.** Stop and find it; do not use the run |
| `max_abs_estu_cap_mean`, `max_abs_estu_std_dev` | whether exposures are standardized as the model says | **a defect in fu**, as above |
| `condition_number_max`, `max_vif` | how nearly the factors duplicate each other | factor returns are poorly separated; look at the correlated styles |
| `estu_count_change` | the change in the estimation universe since the session before | often missing data: check that day's prices, then the monthly review date |
| `imputed_share` | the share of a style's values that were filled in, not observed | missing statements or short history. Expected for Growth in the first years |
| `estu_cap_share_carried_back` | cap on an industry code carried back before the first filing | industry returns lean on assumed codes, early in the history |
| `winsor_hit_rate` | the share of a style's values that were clipped as extreme | the style's distribution is unusual, or its threshold is too tight |
| `max_cooks_distance` | the most any one stock moved that day's regression | one stock dominated the day: check its price and market cap first. A real event in a very large company does it too |
| `share_high_cooks` | how many stocks moved the regression by themselves | usually an extreme market day; check the largest returns for bad prices |
| `bias_statistic` and the two `bias_statistic_..._estu` | realized risk over forecast risk. 1 is right, above 1 means risk was understated | the risk model lagged a change in volatility, if it is one period; a persistent one is a model question |

`winsor_hit_rate` has its own threshold for each style, set on the full history
([ADR 0008](../adr/0008-diagnostics-and-analysis-library.md), amendment 2026-12-27), and the bias threshold
depends on the number of observations. The full catalogue, with every statistic and rule,
is in the module's documentation: `python -c "import fu.diagnostics.factor as d; print(d.__doc__)"`.

## Summarise a run's breaches

One row per breach is too many for a long run. Count them by name and style first:

```python
import os

import pandas as pd

from fu.artifacts.reader import RunArtifact

run = RunArtifact.open(os.environ["RUN"])
rows = pd.DataFrame(run.diagnostic_rows())
breached = rows[rows["breached"]]
print(breached.groupby(["name", "factor_code"], dropna=False).size().sort_values(ascending=False))
```

Then read the statistic over time, breached or not. A level that has always sat near its
threshold is a threshold question; a jump is a data question:

```python
vif = rows[rows["name"] == "max_vif"].set_index("date")["value"]
print(vif.describe())
```

## Changing a threshold

Thresholds are the diagnostics configuration, not the model's. Changing one never makes
a new model version, but it does make a new run, because a run records the thresholds it
was judged by ([ADR 0008](../adr/0008-diagnostics-and-analysis-library.md)). To see what
another setting would flag, without recomputing anything, write a configuration and judge
the finished run with it:

```bash
cat > $W/thresholds.json <<'JSON'
{"rules": [{"scope": "exposure", "name": "max_vif", "kind": "above", "threshold": 1000}]}
JSON
fu --format json diagnose $RUN --diagnostics $W/thresholds.json
```

`rules` replaces the whole list, so this example judges `max_vif` and the bias statistics
only, and exits 0. A changed default is a release of fu, with an amendment to ADR 0008.
