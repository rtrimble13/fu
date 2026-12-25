# Attribution, risk and exposures

`fu.analysis` explains a portfolio with the model: what it was exposed to, where its
return came from, and what its risk is made of. It is the one implementation of these
calculations: alpha-tango's factor skills call it too. It takes data frames and returns
results; it reads no files and no warehouse.

This guide continues from [Running the model](running.md), and reads both of its runs.
The examples are one Python session, in order.

## Load the runs

```python
import glob
import os

import pandas as pd

from fu.artifacts.reader import RunArtifact
from fu.estimation import model_factors
from fu.industries import load_industry_map
from fu.model import US_EQUITY_V1

runs = [RunArtifact.open(path) for path in glob.glob(os.environ["W"] + "/runs/*")]
exposures = pd.concat([r.exposures() for r in runs]).sort_values(["date", "security_id"])
factor_returns = pd.concat([r.small("factor_return") for r in runs])

industry_map = load_industry_map(os.environ["G"] + "/industry_map_synthetic.csv")
factors = model_factors(US_EQUITY_V1, industry_map.industries)
industries = tuple(f.code for f in factors if f.role == "industry")
styles = tuple(f.code for f in factors if f.role == "style")
```

The order of `styles` matters: it is how the `imputed` column's bits and the covariance
matrix are read. Take it from the model, never from a file's columns.

## Describe the portfolio

Holdings are weights at a close: `date`, `security_id`, `weight`. Between two holdings
dates the last weights are held. Here, ten names equally weighted, against a
cap-weighted benchmark of the estimation universe:

```python
start = exposures["date"].min()
universe = exposures[(exposures["date"] == start) & exposures["in_estu"]]
top = universe.nlargest(10, "market_cap")
holdings = top[["date", "security_id"]].assign(weight=1 / len(top))
benchmark = universe[["date", "security_id"]].assign(
    weight=universe["market_cap"] / universe["market_cap"].sum()
)
```

## What is it exposed to?

```python
from fu.analysis import portfolio_exposures

result = portfolio_exposures(
    holdings, exposures, styles, industries, benchmark=benchmark, dates=[start]
)
table = result.factors.set_index("factor_code")
print(table.loc[list(styles), ["portfolio", "benchmark", "active"]].round(2))
print(result.coverage)
```

An exposure of 1 is one standard deviation above the market's cap-weighted average.
Weights are not scaled up for names the model does not cover: `coverage` says how much of
the portfolio is behind the numbers, and `uncovered` names the rest.

## Where did the return come from?

```python
from fu.analysis import performance_attribution

result = performance_attribution(
    holdings, exposures, factor_returns, styles, industries, benchmark=benchmark
)
print(f"active return {result.total_return:.2%}")
print({group: f"{value:.2%}" for group, value in result.groups.items()})
print(result.reconciliation)
assert abs(sum(result.groups.values()) - result.total_return) < 1e-6
```

`groups` splits the return into market, industry, style, specific and unattributed;
`contributions` has every factor. The parts add up to the total, over the whole period
as well as each day. If they cannot, the function raises `ReconciliationError` rather
than report them, which means the exposures and the factor returns are not from the same
runs.

`unattributed` is return the model says nothing about: a name outside its coverage, or a
return that spans a trading halt.

## What is the risk made of?

Risk is a forecast at one close, so it needs that date's weights, exposures and factor
covariance:

```python
from fu.analysis import risk_decomposition
from fu.risk import unpack_upper

covariances = pd.concat([r.small("factor_covariance") for r in runs], ignore_index=True)
latest = covariances.loc[covariances["date"].idxmax()]
matrix = unpack_upper(latest["packed_upper"], int(latest["n_factors"]))
rows = exposures[(exposures["date"] == latest["date"]) & exposures["covered"]]

weights = holdings.set_index("security_id")["weight"]
result = risk_decomposition(weights, rows, matrix, styles, industries)
print(f"forecast volatility {result.total_risk:.1%} a year")
print(f"from factors {result.factor_variance / result.total_variance:.0%}")
print(result.factors.nlargest(5, "share_of_variance")[["factor_code", "share_of_variance"]])
```

Shares are of variance, not of volatility, and a factor that offsets others has a
negative one. The model is a simple one and is expected to understate the risk of a
portfolio that was optimized against it ([methodology](../methodology.md#9-risk)).

## Always read the limitations

Every result has a `limitations` list and a `context`:

```python
for note in result.limitations:
    print("-", note)
```

They name what the numbers leave out: imputed exposures, names with no return, weights
carried forward. Report them with the figures.

## From the warehouse

`duk factor` serves the same columns, in two reads: the exposures and industry in
`exposures`, and the total return, specific return and specific risk in `specific`, to be
joined on `security_id` and `date`. `duk factor models` gives the factors in order, with
their roles.

alpha-tango's skills do this reading, joining and reporting:
[`factor-exposure-report`](https://github.com/rtrimble13/alpha-tango/tree/main/skills/factor-analysis/factor-exposure-report),
[`factor-performance-attribution`](https://github.com/rtrimble13/alpha-tango/tree/main/skills/factor-analysis/factor-performance-attribution)
and
[`factor-risk-decomposition`](https://github.com/rtrimble13/alpha-tango/tree/main/skills/factor-analysis/factor-risk-decomposition).
Use them unless you need something they do not do.
