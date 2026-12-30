"""From descriptors to exposures, and the chunked engine that produces them (ADR 0005).

Each step uses one date's cross-section only:

1. **Winsorize** each descriptor at ``median +/- k x 1.4826 x MAD`` over the ESTU.
2. **Standardize** to a cap-weighted mean of 0 and an equal-weighted standard deviation
   (``ddof = 0``) of 1 over the ESTU. Securities outside the ESTU use its statistics.
3. **Combine** a style's descriptors with the recorded weights, rescaling the weights of
   those present.
4. **Re-standardize**: the *transformed* exposure.
5. **Orthogonalize** where the model says so, on the named styles' final exposures
   (cap-weighted regression with an intercept, on the ESTU), and re-standardize.
6. **Impute** a missing exposure from a regression on Size and industry within the ESTU
   (weights the square root of cap), and flag it.
7. **Re-standardize** once more, so the final exposures, imputed values included, hold
   the moments exactly (ADR 0005, amendment 2026-12-03).

A style with fewer than ``min_style_observations`` observed ESTU values on a date is
*absent* that date: every exposure is NaN and the date is reported. It is never filled
with a default. So is a style with values to impute whose imputation fit is thin: fewer
than ``min_obs_per_imputation_parameter`` (10) observed ESTU values per parameter, the
Size slope plus one level per industry present among them (ADR 0005, amendment
2026-12-04).

:func:`build_exposures` runs the whole engine one calendar month at a time, each chunk
with the lookback its descriptors need, carrying the ESTU state between chunks, so
memory depends on the chunk, not the history (performance budgets).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.compute as pc

from fu import descriptors as desc
from fu.data import V1_ITEMS, Source, chunk_source
from fu.errors import InputError
from fu.frames import PriceFrame, build_price_frame
from fu.fundamentals import FundamentalPanel, fundamental_panel
from fu.industries import IndustryMap, IndustryPanel, SicMap, industry_panel
from fu.model import IMPUTATION_ANCHOR, ModelConfig
from fu.stages import stage, table_fields
from fu.universe import (
    EstuState,
    Universe,
    align_universe,
    carried_cap,
    coverable_ids,
    coverage_mask,
    estimation_universe,
    estu_valid_from,
    filer_status_panel,
    first_review_row,
    impute_delisting_returns,
)

_MAD_SCALE = 1.4826


# ---------------------------------------------------------------------------
# The cross-sectional steps
# ---------------------------------------------------------------------------
def winsorize(
    x: np.ndarray, estu: np.ndarray, k: float, *, among_nonzero: bool = False
) -> tuple[np.ndarray, int]:
    """Clip at ``median +/- k x 1.4826 x MAD`` of the ESTU's values; the count clipped.

    With a MAD of 0 (half the ESTU on one value) nothing is clipped: the bounds would
    collapse onto the median.

    ``among_nonzero``: the median and MAD are the ESTU's nonzero values', and a zero is
    left as it is (``ModelConfig.winsor_among_nonzero``). A descriptor whose zero is a
    state, such as a non-payer's dividend yield, is then clipped by the spread of the
    values it measures, however many zeros the ESTU holds.
    """
    ref = x[estu & np.isfinite(x)]
    if among_nonzero:
        ref = ref[ref != 0.0]
    if ref.size == 0:
        return x.copy(), 0
    med = float(np.median(ref))
    mad = float(np.median(np.abs(ref - med))) * _MAD_SCALE
    if mad == 0.0:
        return x.copy(), 0
    lo, hi = med - k * mad, med + k * mad
    with np.errstate(invalid="ignore"):
        outside = (x < lo) | (x > hi)
        if among_nonzero:
            outside &= x != 0.0
            return np.where(outside, np.clip(x, lo, hi), x), int(np.sum(outside))
        hits = int(np.sum(outside))
    return np.clip(x, lo, hi), hits


def check_winsor_among_nonzero(config: ModelConfig) -> None:
    """Refuse a ``winsor_among_nonzero`` entry that is not one of the model's descriptors.

    A misspelt name would otherwise change nothing, silently.
    """
    used = {d for s in config.styles for d, _ in s.descriptors}
    unknown = sorted(set(config.winsor_among_nonzero) - used)
    if unknown:
        raise InputError(
            "winsor_among_nonzero names descriptors the model does not use: " + ", ".join(unknown)
        )


def standardize_with(
    x: np.ndarray, cap: np.ndarray, estu: np.ndarray
) -> tuple[np.ndarray, float, float]:
    """:func:`standardize`, and the shift and scale it applied (NaN when it gave none)."""
    ref = estu & np.isfinite(x)
    if ref.sum() < 2:
        return np.full_like(x, np.nan), float("nan"), float("nan")
    mean = float(np.dot(cap[ref], x[ref]) / cap[ref].sum())
    sd = float(np.std(x[ref]))
    if sd == 0.0:
        return np.full_like(x, np.nan), float("nan"), float("nan")
    return (x - mean) / sd, mean, sd


def standardize(x: np.ndarray, cap: np.ndarray, estu: np.ndarray) -> np.ndarray:
    """Cap-weighted mean 0 and equal-weighted sd 1 over the ESTU's observed values."""
    return standardize_with(x, cap, estu)[0]


def combine(parts: list[tuple[np.ndarray, float]]) -> np.ndarray:
    """Weighted sum of standardized descriptors, rescaling the weights of those present."""
    values = np.stack([p for p, _ in parts])
    weights = np.asarray([w for _, w in parts])[:, None] * np.isfinite(values)
    total = weights.sum(axis=0)
    with np.errstate(invalid="ignore"):
        out = np.nansum(values * weights, axis=0) / total
    masked: np.ndarray = np.where(total > 0, out, np.nan)
    return masked


def orthogonalize(
    y: np.ndarray, on: list[np.ndarray], cap: np.ndarray, estu: np.ndarray
) -> np.ndarray:
    """Residual of ``y`` on an intercept and ``on``, fitted cap-weighted on the ESTU."""
    x = np.column_stack([np.ones_like(y), *on])
    fit = estu & np.isfinite(y) & np.all(np.isfinite(x), axis=1)
    if fit.sum() <= x.shape[1]:
        return np.full_like(y, np.nan)
    w = np.sqrt(cap[fit])[:, None]
    coef, *_ = np.linalg.lstsq(x[fit] * w, y[fit] * w[:, 0], rcond=None)
    return np.asarray(y - x @ coef)


def impute(
    y: np.ndarray,
    size: np.ndarray,
    industry: np.ndarray,
    cap: np.ndarray,
    estu: np.ndarray,
    coverage: np.ndarray,
    min_obs_per_parameter: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Fill coverage rows missing ``y`` from a regression on Size and industry (ESTU).

    Weighted least squares, weights the square root of cap. The design is Size plus one
    dummy per industry present among the fitted rows (no intercept). A security whose
    industry is not among them takes the ESTU cap-weighted average of the industry
    terms. Returns the filled values and the imputed flags, or ``None`` when values are
    missing and the fit is too thin: fewer than ``min_obs_per_parameter`` fitted rows per
    parameter, the parameters being the Size slope and one level per industry present
    among the fitted rows (an industry with no fitted row is not one). The caller marks
    the style absent that date rather than fill it from a thin fit or leave it half
    filled (the audit before M9, minor finding 1; ADR 0005, amendment 2026-12-04).
    """
    missing = coverage & ~np.isfinite(y) & np.isfinite(size)
    if not missing.any():
        return y, np.zeros_like(missing)
    fit = estu & np.isfinite(y) & np.isfinite(size) & (industry >= 0)
    inds = np.unique(industry[fit])
    parameters = 1 + len(inds)
    observed = int(fit.sum())
    if observed <= parameters or observed < min_obs_per_parameter * parameters:
        return None
    col = {int(i): k for k, i in enumerate(inds.tolist())}
    x = np.zeros((len(y), 1 + len(inds)))
    x[:, 0] = np.nan_to_num(size)
    for row in np.flatnonzero(industry >= 0):
        k = col.get(int(industry[row]))
        if k is not None:
            x[row, 1 + k] = 1.0
    w = np.sqrt(np.sqrt(cap[fit]))[:, None]
    coef, *_ = np.linalg.lstsq(x[fit] * w, y[fit] * w[:, 0], rcond=None)
    industry_terms = coef[1:]
    shares = np.array([cap[fit & (industry == i)].sum() for i in inds])
    average = float(np.dot(shares, industry_terms) / shares.sum())
    pred = size * coef[0]
    known = np.array([int(i) in col for i in industry])
    term = np.array(
        [
            industry_terms[col[int(i)]] if k else average
            for i, k in zip(industry, known, strict=True)
        ]
    )
    out = y.copy()
    out[missing] = pred[missing] + term[missing]
    return out, missing


@dataclass
class CrossSection:
    """One date's exposures for every coverage security."""

    transformed: dict[str, np.ndarray]
    final: dict[str, np.ndarray]
    imputed: dict[str, np.ndarray]
    absent: list[str]
    winsor_hits: dict[str, int]
    #: Per style, the shift and scale of step 7: on every row it did not impute, the
    #: final exposure is ``(pre - shift) / scale``, where ``pre`` is the value entering
    #: step 6. For a style the model does not orthogonalize, ``pre`` is the transformed
    #: exposure, so ``transformed = final * scale + shift`` there (ADR 0006, amendment).
    restandardized: dict[str, tuple[float, float]] = field(default_factory=dict)


def exposures_on(
    raw: dict[str, np.ndarray],
    cap: np.ndarray,
    estu: np.ndarray,
    coverage: np.ndarray,
    industry: np.ndarray,
    config: ModelConfig,
) -> CrossSection:
    """Every style's exposures on one date, through steps 1 to 7."""
    if config.styles[0].code != IMPUTATION_ANCHOR:
        raise InputError("the model's first style must be size: the others are imputed on it")
    estu = estu & coverage
    check_winsor_among_nonzero(config)
    nonzero = set(config.winsor_among_nonzero)
    out = CrossSection({}, {}, {}, [], {}, {})
    for style in config.styles:
        parts = []
        for code, weight in style.descriptors:
            if code in desc.DERIVED:
                base = out.final[desc.DERIVED[code]]
                values = base**3
            else:
                values = raw[code]
            values = np.where(coverage, values, np.nan)
            clipped, hits = winsorize(
                values, estu, config.winsor_mads, among_nonzero=code in nonzero
            )
            out.winsor_hits[code] = hits
            parts.append((standardize(clipped, cap, estu), weight))
        transformed = standardize(combine(parts), cap, estu)
        observed = int(np.sum(estu & np.isfinite(transformed)))
        if observed < config.min_style_observations:
            nan = np.full(len(cap), np.nan)
            out.transformed[style.code] = nan
            out.final[style.code] = nan
            out.imputed[style.code] = np.zeros(len(cap), bool)
            out.absent.append(style.code)
            continue
        final = transformed
        if style.orthogonalize_against:
            on = [out.final[s] for s in style.orthogonalize_against]
            final = standardize(orthogonalize(final, on, cap, estu), cap, estu)
        imputed = np.zeros(len(cap), bool)
        if style.code != IMPUTATION_ANCHOR:
            anchor = out.final[IMPUTATION_ANCHOR]
            filled = impute(
                final,
                anchor,
                industry,
                cap,
                estu,
                coverage,
                config.min_obs_per_imputation_parameter,
            )
            if filled is None:
                # Values are missing and the imputation fit is too thin: the style is
                # absent that date, never filled from a thin fit nor left with holes.
                nan = np.full(len(cap), np.nan)
                out.transformed[style.code] = nan
                out.final[style.code] = nan
                out.imputed[style.code] = np.zeros(len(cap), bool)
                out.absent.append(style.code)
                continue
            final, imputed = filled
            final, shift, scale = standardize_with(final, cap, estu)
            out.restandardized[style.code] = (shift, scale)
        out.transformed[style.code] = np.where(coverage, transformed, np.nan)
        out.final[style.code] = np.where(coverage, final, np.nan)
        out.imputed[style.code] = imputed & coverage
    return out


# ---------------------------------------------------------------------------
# The chunked engine
# ---------------------------------------------------------------------------
#: Calendar days read before a chunk: covers the longest descriptor window (252
#: sessions), the one before it (the market return's previous cap) and a margin.
LOOKBACK_DAYS = 460


@dataclass
class ExposureChunk:
    """One chunk's output: a row per coverage security and session."""

    rows: pd.DataFrame
    lineage: list[dict[str, Any]]
    state: EstuState
    absent: dict[str, list[str]] = field(default_factory=dict)  # date -> styles absent
    winsor_hits: dict[str, dict[str, int]] = field(default_factory=dict)
    #: The chunk's sessions (every one, including those with no covered security).
    sessions: np.ndarray = field(default_factory=lambda: np.zeros(0, "datetime64[D]"))
    #: Every security's total return on each of the chunk's sessions where it has one:
    #: ``security_id``, ``date``, ``total_return``, ``sessions_spanned`` and
    #: ``return_imputed`` (a delisting return placed by ADR 0003's rule). The estimation
    #: pairs these with the previous session's exposures (ADR 0002).
    returns: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: date -> style -> (shift, scale) of step 7 (:class:`CrossSection`).
    restandardized: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)


def _months(start: date, end: date) -> Iterator[tuple[date, date]]:
    cur = date(start.year, start.month, 1)
    while cur <= end:
        nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        yield max(cur, start), min(nxt - timedelta(days=1), end)
        cur = nxt


def build_exposures(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    start: date,
    end: date,
    state: EstuState | None = None,
) -> Iterator[ExposureChunk]:
    """Exposures for every session in [start, end], one calendar month per chunk.

    The chunks read through one :func:`~fu.data.chunk_source`: prices are carried
    (:class:`~fu.data.CarriedPrices`), so each chunk reads only the dates the chunk
    before it did not, and statements, the universe and filings are read about once a
    year and sliced (:class:`~fu.data.ReadAhead`). Every chunk gets the same rows as
    its own reads would give."""
    state = state or EstuState()
    codes = config.descriptor_codes
    source = chunk_source(source, end)
    for chunk_start, chunk_end in _months(start, end):
        with stage("chunk", date_from=str(chunk_start), date_to=str(chunk_end)):
            chunk = _build_chunk(
                source, config, sic_map, industry_map, chunk_start, chunk_end, state, codes
            )
        state = chunk.state
        yield chunk


@dataclass
class ChunkInputs:
    """A chunk's reads, aligned on its frame: everything the ESTU is decided from.

    Shared by the engine (:func:`build_exposures`) and the industry census
    (:mod:`fu.census`), so the census sees the universe exactly as a run does.
    """

    frame: PriceFrame
    universe: Universe
    fundamentals: FundamentalPanel
    industries: IndustryPanel
    cap: np.ndarray
    coverage: np.ndarray
    filer: np.ndarray
    lineage: list[dict[str, Any]]
    #: The chunk's first row in the frame (rows before it are lookback).
    lo: int
    #: The day the chunk's calendar is complete through (its last day).
    complete: np.datetime64


def chunk_inputs(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    chunk_start: date,
    chunk_end: date,
    state: EstuState,
) -> ChunkInputs:
    """Read one chunk with its lookback and build the panels the ESTU needs."""
    read_from = chunk_start - timedelta(days=LOOKBACK_DAYS)
    # Each read is released as soon as it is consumed: memory follows the chunk's
    # arrays, not the reads behind them. Only the lineage blocks are kept.
    lineage: list[dict[str, Any]] = []
    with stage("read.rates") as log:
        rates = source.rates(read_from, chunk_end)
        log.update(table_fields(rates.table))
    with stage("read.prices") as log:
        prices = source.prices(read_from, chunk_end)
        log.update(table_fields(prices.table))
    with stage("read.universe") as log:
        universe_read = source.universe(read_from, chunk_end)
        log.update(table_fields(universe_read.table))
    with stage("frame") as log:
        # Narrow before widening: only a security the coverage universe can hold gets a
        # column (fund, ETF and secondary-class bars are a third or more of the read),
        # and nothing reads another's column (coverable_ids says why).
        coverable = coverable_ids(universe_read.table)
        bars = prices.table.filter(pc.is_in(prices.table["security_id"], value_set=coverable))
        frame = build_price_frame(bars, rates.table)
        log.update(sessions=len(frame.sessions), securities=len(frame.ids))
    lineage += [rates.lineage, prices.lineage, *prices.more_lineage]
    del rates, prices, bars
    universe = align_universe(universe_read.table, frame.ids)
    lineage.append(universe_read.lineage)
    del universe_read
    with stage("read.statements") as log:
        # Only the frame's securities: their versions are all fundamental_panel reads.
        statements = source.statements(V1_ITEMS, read_from, chunk_end, frame.ids.tolist())
        log.update(table_fields(statements.table))
    with stage("read.classification") as log:
        classification = source.classification()
        log.update(table_fields(classification.table))
    with stage("read.filings") as log:
        filings = source.filings(read_from, chunk_end)
        log.update(table_fields(filings.table))
    lineage += [statements.lineage, *statements.more_lineage]
    lineage += [classification.lineage, filings.lineage]
    with stage("filer_status"):
        filer = filer_status_panel(filings.table, frame.sessions, frame.ids, config.estu)
    del filings

    impute_delisting_returns(frame, universe, config.delisting)
    complete = np.datetime64(chunk_end, "D")
    lo = int(np.searchsorted(frame.sessions, np.datetime64(chunk_start, "D")))
    # Fundamentals are derived only where something reads them: the output rows and the
    # ESTU reviews still to be made. Earlier rows need only whether a statement is known.
    needed_from = min(lo, first_review_row(frame, state, config.estu, complete))
    with stage("fundamentals", rows=len(frame.sessions) - needed_from):
        fundamentals = fundamental_panel(
            statements.table, statements.extras["splits"], frame.sessions, frame.ids, needed_from
        )
    del statements
    with stage("industries"):
        industries = industry_panel(
            classification.table, sic_map, industry_map, frame.sessions, frame.ids
        )
    cap = carried_cap(frame, config.max_stale_sessions)
    coverage = coverage_mask(frame, universe, fundamentals, cap)
    return ChunkInputs(
        frame, universe, fundamentals, industries, cap, coverage, filer, lineage, lo, complete
    )


def _build_chunk(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    chunk_start: date,
    chunk_end: date,
    state: EstuState,
    codes: tuple[str, ...],
) -> ExposureChunk:
    inputs = chunk_inputs(source, config, sic_map, industry_map, chunk_start, chunk_end, state)
    frame, universe, fundamentals = inputs.frame, inputs.universe, inputs.fundamentals
    industries, cap, coverage = inputs.industries, inputs.cap, inputs.coverage
    lineage, lo, complete = inputs.lineage, inputs.lo, inputs.complete
    first_valid = estu_valid_from(frame, state, config.estu, complete)
    with stage("estu"):
        estu, new_state = estimation_universe(
            frame,
            universe,
            fundamentals,
            industries,
            coverage,
            cap,
            config.estu,
            state,
            complete,
            inputs.filer,
        )
    del inputs
    if first_valid > lo:
        raise InputError(
            f"no ESTU review covers {chunk_start}: the frame holds no full trading window "
            "before it and no ESTU state was given"
        )
    out_rows = np.arange(lo, len(frame.sessions))
    ctx = desc.Context(
        frame=frame,
        fundamentals=fundamentals,
        coverage=coverage,
        cap=cap,
        out_rows=out_rows,
        max_statement_age_days=config.max_statement_age_days,
        max_annual_age_days=config.max_annual_age_days,
        exchange=universe.exchange,
    )
    with stage("descriptors"):
        raw = desc.compute(codes, ctx)
    with stage("exposures", sessions=len(out_rows)):
        records: list[pd.DataFrame] = []
        absent: dict[str, list[str]] = {}
        hits: dict[str, dict[str, int]] = {}
        restd: dict[str, dict[str, tuple[float, float]]] = {}
        style_codes = [s.code for s in config.styles]
        for k, row in enumerate(out_rows):
            cov = coverage[row]
            if not cov.any():
                continue
            cs = exposures_on(
                {c: v[k] for c, v in raw.items()},
                cap[row],
                estu[row],
                cov,
                industries.code[row],
                config,
            )
            day = str(frame.sessions[row])
            if cs.absent:
                absent[day] = cs.absent
            hits[day] = cs.winsor_hits
            restd[day] = cs.restandardized
            keep = np.flatnonzero(cov)
            mask = np.zeros(len(keep), np.int32)
            for bit, s in enumerate(style_codes):
                mask |= cs.imputed[s][keep].astype(np.int32) << bit
            data: dict[str, Any] = {
                "security_id": frame.ids[keep],
                "date": np.full(len(keep), frame.sessions[row]),
                "industry": [
                    industries.industries[c] if c >= 0 else None for c in industries.code[row][keep]
                ],
                "industry_carried_back": industries.carried_back[row][keep],
                "in_estu": estu[row][keep],
                "cap": cap[row][keep],
                "imputed_mask": mask,
                "estimated_fundamentals": fundamentals.estimated[fundamentals.at(row)][keep],
                "knowledge_date": fundamentals.knowledge_date[fundamentals.at(row)][keep],
            }
            for c, v in raw.items():
                data[f"d_{c}"] = v[k][keep]
            for s in style_codes:
                data[f"t_{s}"] = cs.transformed[s][keep]
                data[f"x_{s}"] = cs.final[s][keep]
            records.append(pd.DataFrame(data))
        rows = pd.concat(records, ignore_index=True) if records else pd.DataFrame()
    ret = frame.total_return[out_rows]
    r_t, r_j = np.nonzero(np.isfinite(ret))
    returns = pd.DataFrame(
        {
            "security_id": frame.ids[r_j],
            "date": frame.sessions[out_rows][r_t],
            "total_return": ret[r_t, r_j],
            "sessions_spanned": frame.sessions_spanned[out_rows][r_t, r_j],
            "return_imputed": frame.imputed_return[out_rows][r_t, r_j],
        }
    )
    return ExposureChunk(
        rows,
        lineage,
        new_state,
        absent,
        hits,
        frame.sessions[out_rows].copy(),
        returns,
        restd,
    )


def first_fully_observed(
    rows: pd.DataFrame, styles: tuple[str, ...], share: float = 0.9
) -> dict[str, str | None]:
    """Per style, the first date on which ``share`` of ESTU cap is observed, not imputed.

    ADR 0005's definition. ``rows`` is the engine's output over the history measured;
    a style never reaching the share maps to None.
    """
    out: dict[str, str | None] = {}
    estu = rows[rows["in_estu"]]
    for bit, style in enumerate(styles):
        bits = np.right_shift(estu["imputed_mask"].to_numpy(), bit) & 1
        observed = estu[f"x_{style}"].notna() & (bits == 0)
        cap_obs = (estu["cap"] * observed).groupby(estu["date"]).sum()
        cap_all = estu["cap"].groupby(estu["date"]).sum()
        ok = (cap_obs / cap_all) >= share
        hit = ok[ok]
        out[style] = str(pd.Timestamp(hit.index[0]).date()) if len(hit) else None
    return out
