"""The model configuration the exposure engine reads (ADRs 0003, 0004, 0005).

Every number that changes an exposure lives here, as data, so that it is recorded in
the model configuration and covered by its hash (ADR 0009). ``US_EQUITY_V1`` holds
the v1 defaults; a test or a research run builds its own with
``dataclasses.replace``. Nothing reads a threshold from anywhere else.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

#: The 14 v1 styles, in the order the model's factor list gives them.
V1_STYLES: tuple[str, ...] = (
    "size",
    "nonlinear_size",
    "beta",
    "residual_volatility",
    "momentum",
    "short_term_reversal",
    "value",
    "earnings_yield",
    "growth",
    "leverage",
    "liquidity",
    "dividend_yield",
    "profitability",
    "investment",
)


#: The style the others are imputed on (step 6). It is itself never imputed or
#: re-standardized, so its transformed and final exposures are equal.
IMPUTATION_ANCHOR = "size"


@dataclass(frozen=True)
class EstuRule:
    """ADR 0003's estimation-universe rule."""

    exchanges: tuple[str, ...] = ("NYSE", "NASDAQ", "AMEX")
    #: Sharadar categories counted as common stock, whatever domicile their prefix
    #: names. Read from the security's *current* vendor row (fafnir holds no history
    #: of it), so only the instrument type is taken from it: domicile is the filer
    #: rule's, point in time (ADR 0003, amendment 2026-12-03 M4b). An ADR is a
    #: depositary receipt, another instrument, and stays out. To be checked against
    #: the warehouse's vocabulary on the host.
    common_stock_categories: tuple[str, ...] = (
        "Domestic Common Stock",
        "Domestic Common Stock Primary Class",
        "Domestic Common Stock Secondary Class",
        "Canadian Common Stock",
        "Canadian Common Stock Primary Class",
        "Canadian Common Stock Secondary Class",
        "Foreign Common Stock",
        "Foreign Common Stock Primary Class",
        "Foreign Common Stock Secondary Class",
    )
    #: EDGAR form types a domestic filer files (its periodic reports). An amendment
    #: (``/A``) counts as its form.
    domestic_forms: tuple[str, ...] = (
        "10-K",
        "10-K405",
        "10-KSB",
        "10-KSB40",
        "10-KT",
        "10-Q",
        "10-QSB",
        "10-QT",
    )
    #: EDGAR form types a foreign private issuer files instead.
    foreign_forms: tuple[str, ...] = ("20-F", "40-F", "6-K")
    #: A security with no filing of either family yet is not a domestic filer. True
    #: would admit it on the vendor's current category alone, a look-ahead.
    unknown_filer_is_domestic: bool = False
    currency: str = "USD"
    min_median_price: float = 1.0
    price_window: int = 20
    min_history_sessions: int = 60
    trading_window: int = 63
    min_traded_share: float = 0.90
    cap_entry_share: float = 0.98
    cap_exit_share: float = 0.99


@dataclass(frozen=True)
class DelistingRule:
    """ADR 0003's delisting-return imputation, by the vendor's terminal event."""

    #: Reasons counted as bankruptcy, liquidation, or a performance or regulatory
    #: delisting.
    distressed_reasons: tuple[str, ...] = ("bankruptcyliquidation", "regulatorydelisting")
    #: Reasons counted as a merger or acquisition (nothing lost after the last trade).
    merger_reasons: tuple[str, ...] = ("acquisitionby", "mergerto")
    distressed_nyse_amex: float = -0.30
    distressed_nasdaq: float = -0.55
    merger: float = 0.0
    unknown: float = -0.30
    #: How long a security that left the coverage universe keeps its last cross-section
    #: row, waiting for its imputed delisting return (sessions). The return lands when
    #: the delisting is known, which can be after coverage ended (the audit before M9,
    #: finding C1); within this many sessions it still enters the regression.
    carry_sessions: int = 252


@dataclass(frozen=True)
class Style:
    """One style: its descriptors and their weights (ADR 0005)."""

    code: str
    descriptors: tuple[tuple[str, float], ...]
    orthogonalize_against: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # The model document holds a style's descriptors as a mapping, so a repeat would
        # collapse there while the exposure counts it twice: two configurations with
        # different numbers under one config_hash (the audit before M9, R2-2).
        codes = [c for c, _ in self.descriptors]
        repeated = sorted({c for c in codes if codes.count(c) > 1})
        if repeated:
            raise ValueError(
                f"style {self.code} lists descriptor(s) {', '.join(repeated)} more than once"
            )


@dataclass(frozen=True)
class ModelConfig:
    """Everything in the exposure engine that changes a number."""

    name: str = "us_equity_v1"
    #: The version label. Not part of the hash: two labels on one configuration are
    #: refused by fafnir as the same model version (ADR 0009).
    version: str = "1"
    model_family: str = "barra_xs"
    start_date: str = "1999-01-04"
    estu: EstuRule = field(default_factory=EstuRule)
    delisting: DelistingRule = field(default_factory=DelistingRule)
    #: Winsorize at median +/- k x 1.4826 x MAD over the ESTU.
    winsor_mads: float = 5.0
    #: Descriptors winsorized among their nonzero values: the median and MAD are those
    #: of the ESTU's nonzero values, and a zero is left as it is. For a descriptor whose
    #: zero is a state rather than a measurement (a non-payer's dividend yield): with
    #: half the ESTU at zero the MAD is 0 and nothing would be clipped at all (ADR 0008,
    #: amendment 2026-12-21; us_equity_v1 version 4). Left out of the hashed
    #: configuration when empty, so the versions before it keep their hashes.
    winsor_among_nonzero: tuple[str, ...] = ()
    #: A coverage security's market cap is carried from its last bar for at most
    #: this many sessions; after that it leaves the coverage universe.
    max_stale_sessions: int = 21
    #: Fundamental values older than this (fiscal date to the as-of date) are not used.
    max_statement_age_days: int = 450
    #: The same for the fiscal-year values behind Growth: a year's report arrives up to
    #: about 90 days after year end and is current for a further year.
    max_annual_age_days: int = 550
    #: A style with fewer observed ESTU values than this on a date is absent that date:
    #: too few to standardize or to impute from.
    min_style_observations: int = 30
    #: Imputing a style's missing values needs at least this many observed ESTU values
    #: per parameter of the imputation regression: the Size slope plus one level per
    #: industry present among the fitted rows (an industry with no observed name is not
    #: a parameter; its names take the average industry term). Below that the style is
    #: absent that date, never filled from a thin fit (the owner's decision on the
    #: audit's minor finding 1, 2026-12-04; ADR 0005, amendment).
    min_obs_per_imputation_parameter: int = 10
    #: The style list and each style's descriptor weights (ADR 0005).
    styles: tuple[Style, ...] = (
        Style("size", (("log_cap", 1.0),)),
        Style("nonlinear_size", (("size_cubed", 1.0),), ("size",)),
        Style("beta", (("beta", 1.0),)),
        Style(
            "residual_volatility",
            (("dastd", 0.75), ("cmra", 0.15), ("hsigma", 0.10)),
            ("beta", "size"),
        ),
        Style("momentum", (("momentum", 1.0),)),
        Style("short_term_reversal", (("short_term_reversal", 1.0),)),
        Style("value", (("book_to_price", 1.0),)),
        Style("earnings_yield", (("earnings_to_price", 0.75), ("cash_flow_to_price", 0.25))),
        Style("growth", (("sales_growth", 0.5), ("earnings_growth", 0.5))),
        Style("leverage", (("market_leverage", 0.5), ("debt_to_assets", 0.5))),
        Style("liquidity", (("stom", 0.35), ("stoq", 0.35), ("stoa", 0.30))),
        Style("dividend_yield", (("dividend_to_price", 1.0),)),
        Style("profitability", (("gross_profit_to_assets", 0.5), ("return_on_equity", 0.5))),
        Style("investment", (("asset_growth", 0.5), ("share_issuance", 0.5))),
    )
    # -- Estimation (ADR 0002) -------------------------------------------------
    #: The data-error screen: a one-session total return at or below -100% or above
    #: this is implausible on its face. It is left out of the regression, flagged, and
    #: given no specific return. Nothing else is trimmed in v1.
    return_screen_max: float = 5.0
    #: A day's regression needs at least this many observations beyond its parameters;
    #: with fewer it is not run, and the day's factor returns are absent (reported).
    min_regression_dof: int = 5
    # -- Risk (ADR 0007) ---------------------------------------------------------
    #: EWMA half-life, in sessions, of the factor covariance.
    factor_cov_half_life: int = 126
    #: Complete sessions (every factor estimated) added before a covariance is produced.
    factor_cov_min_sessions: int = 252
    #: EWMA half-life, in sessions, of each security's specific variance.
    specific_half_life: int = 84
    #: Specific returns a security needs before its own EWMA is its forecast; with
    #: fewer, the structural fallback is used and flagged.
    specific_min_obs: int = 63
    #: Base level of every factor-mimicking index on the model's first date.
    index_base_level: float = 100.0
    #: The SIC -> Fama-French 49 table and the 49 -> model-industry map, as versioned
    #: files with their sha256 (ADR 0004). Empty until a map is published; a run
    #: without them is refused, never run on a default.
    sic_map_sha256: str = ""
    industry_map_sha256: str = ""
    #: Research descriptor modules outside ``fu.descriptors`` that this model's styles
    #: need, as ``(file name, sha256)`` pairs (``fu model new --add``; ADR 0009,
    #: amendment). In the hash, so a changed module is a changed model; left out of the
    #: configuration entirely when empty, so a model that uses none (every library
    #: model) keeps its hash.
    descriptor_modules: tuple[tuple[str, str], ...] = ()

    def style(self, code: str) -> Style:
        for s in self.styles:
            if s.code == code:
                return s
        raise KeyError(code)

    @property
    def descriptor_codes(self) -> tuple[str, ...]:
        """Every descriptor a style uses, in style order, without repeats."""
        seen: dict[str, None] = {}
        for s in self.styles:
            for code, _ in s.descriptors:
                seen.setdefault(code, None)
        return tuple(seen)

    @property
    def transformed_rule(self) -> dict[str, str]:
        """For every style, how its transformed exposure is had from the exposure files.

        - ``stored``: the style is orthogonalized, so its final exposure is another
          variable and the file carries ``<style>__transformed``.
        - ``equal``: the imputation anchor (:data:`IMPUTATION_ANCHOR`, Size) is neither
          orthogonalized, imputed nor re-standardized, so transformed equals final.
        - ``recovered``: ``final * scale + shift`` on rows whose ``imputed`` bit is
          clear, with the date's step-7 constants in ``diagnostic.parquet``.

        These are the same predicates :func:`fu.exposures.cross_section` branches on,
        so the declaration cannot drift from what the pipeline does. Every style is
        named: a reader never infers a rule from an absent column.
        """
        rule: dict[str, str] = {}
        for s in self.styles:
            if s.orthogonalize_against:
                rule[s.code] = "stored"
            elif s.code == IMPUTATION_ANCHOR:
                rule[s.code] = "equal"
            else:
                rule[s.code] = "recovered"
        return rule

    @property
    def transformed_stored(self) -> tuple[str, ...]:
        """Styles whose exposure files carry a ``<style>__transformed`` column.

        Those the model orthogonalizes: their final exposure is another variable. For
        every other style the transformed exposure is recoverable from the final one
        (ADR 0006, amendment 2026-12-03, item 4): equal for ``size``, which is neither
        orthogonalized nor imputed; otherwise ``final * scale + shift`` on rows not
        imputed, with the date's step-7 shift and scale in ``diagnostic.parquet``.
        """
        return tuple(s.code for s in self.styles if s.orthogonalize_against)

    def as_config(self) -> dict[str, Any]:
        """The configuration as plain data, for the model document and its hash.

        It includes, under ``artifact``, the rule a reader of the exposure files needs:
        which styles carry a transformed column (:attr:`transformed_stored`).
        """
        data = asdict(self)
        for key in ("name", "version", "model_family", "start_date", "styles"):
            data.pop(key)
        if not self.descriptor_modules:
            data.pop("descriptor_modules")
        else:
            data["descriptor_modules"] = [list(m) for m in self.descriptor_modules]
        if not self.winsor_among_nonzero:
            data.pop("winsor_among_nonzero")
        else:
            data["winsor_among_nonzero"] = list(self.winsor_among_nonzero)
        data["artifact"] = {
            "transformed_stored_for": list(self.transformed_stored),
            "transformed_rule": self.transformed_rule,
            "transformed_recovered_from": [
                "diagnostic:exposure/restandardize_shift",
                "diagnostic:exposure/restandardize_scale",
            ],
        }
        return data


US_EQUITY_V1 = ModelConfig()
