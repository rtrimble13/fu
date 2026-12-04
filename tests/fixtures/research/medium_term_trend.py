"""A research descriptor module, for the lifecycle tests and as the add-factor example.

``fu factor add --from-module`` imports a file like this one: each ``@descriptor``
function registers a descriptor the new factor combines. It reads only what its
``inputs`` declare, and only rows up to the output row (the exposure for date t is
known at the close of t; CLAUDE.md, invariant 1).

``medium_term_trend``: the sum of log returns over the 63 sessions ending 21 sessions
before the date, where at least half of those sessions have a return.
"""

from __future__ import annotations

import numpy as np

from fu.descriptors import Context, descriptor

LENGTH = 63
SKIP = 21


@descriptor("medium_term_trend", ("prices.total_return",), LENGTH + SKIP)
def medium_term_trend(ctx: Context) -> np.ndarray:
    log_r = np.log1p(ctx.returns)
    seen = np.isfinite(log_r)
    total = np.vstack([np.zeros((1, log_r.shape[1])), np.cumsum(np.where(seen, log_r, 0.0), 0)])
    count = np.vstack([np.zeros((1, log_r.shape[1])), np.cumsum(seen, 0)])
    end = ctx.out_rows - SKIP + 1  # one past the last row summed
    start = end - LENGTH
    ok = start >= 0
    out = np.full((len(ctx.out_rows), log_r.shape[1]), np.nan)
    s, e = start[ok], end[ok]
    sums = total[e] - total[s]
    n = count[e] - count[s]
    out[ok] = np.where(n >= LENGTH / 2, sums, np.nan)
    return out
