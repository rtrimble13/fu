# ADR 0004: Industry factors come from point-in-time SEC SIC codes

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0003](0003-universe-and-point-in-time-rules.md);
  the fafnir ADR that adds classification history from SEC EDGAR (master roadmap
  milestone M0b)
- R-IDs: R1, R2, R6

## Context

Industry factors are central to this kind of model: every security has exposure 1 to one
industry. The classification must be the one that applied on each date. Using today's
industry for 1999 is look-ahead, and it is simply wrong for a company that changed its
business.

Discovery found that the warehouse held classification only as of today, with no
history, and that it was weak for dead companies: about 2,100 delisted securities had no
sector, and a spot check found Enron filed under capital markets. Licensed
classifications such as GICS are out of scope because buying data is out of scope.

The owner decided that point-in-time classification is a prerequisite: no backfill until
it exists. The source is the SEC's EDGAR system. Every filing's header carries the
Standard Industrial Classification (SIC) code the SEC had assigned to the filer. A
sampling check of 42 companies, four annual reports each across their history, confirmed
that the header code is the code *at filing time* and changes with the business:
MicroStrategy 7372 then 6199; Amazon 2731 in 1998 then 5961; Enron 5172 through 2000
then 6211 in 2001; Corning 3220, then 3661, then 3357. Coverage reaches back to
1994-1997 where filings exist.

fafnir loads this history and serves it as of any date. This ADR decides how fu turns it
into industry factors.

## Decision

1. **Source.** fu reads each security's SIC code as of the exposure date from fafnir,
   through `duk`. It never reads a current-only classification.
2. **Mapping.** SIC code, to the Fama-French 49 industries (a published, rule-based
   mapping from SIC ranges), to about 30 model industries.
3. **Minimum size.** A model industry must hold at least 20 ESTU names. An industry
   thinner than that is merged into its nearest neighbour.
4. **The merge map is data, not code.** The SIC-to-49 table and the 49-to-model table are
   versioned files in fu, recorded in the model configuration and covered by its hash.
   The map is fixed for a model version; it is not re-derived each day. It is built once
   from ESTU counts over the whole history, so that no industry falls below the minimum
   for long, and the build is recorded.
5. **Exposure.** Membership is 0 or 1. Fractional membership across several industries
   would need a new ADR.
6. **Before the first matched filing.** A security's earliest known code is carried back
   to its first trading date, and those rows are flagged as carried back.
7. **No code at all.** A security with no SIC history (for example, no match between its
   warehouse identity and an SEC filer) is outside the ESTU. It still gets style
   exposures; its industry is imputed as unclassified and it takes no part in the
   regression.
8. **SIC codes with no Fama-French industry** go to a recorded "other" bucket, which is
   subject to the same minimum size.

## Consequences

- Industry factors have no classification look-ahead from the first filing onward.
- The backfill cannot start until fafnir's classification history is loaded and reviewed.
  This moves schedule risk to the front of the project.
- SEC-assigned SIC is coarser than a commercial classification and sometimes odd: Enron
  ends its life under a broker-dealer code, and some manufacturers sit under wholesale
  codes. The methodology guide says so. The diagnostics report industry counts and flag
  thin or fast-changing industries.
- Carried-back codes are a mild, flagged form of look-ahead for the months before a
  company's first electronic filing. The share of ESTU cap resting on them is a reported
  diagnostic.
- Changing the mapping changes model outputs, so it is a new model version.

## Alternatives considered

- **Today's classification applied to all history.** This was the first recommendation
  for v1, as a documented compromise. The owner chose to remove the look-ahead instead.
- **The warehouse's 11 current sectors.** Simplest, coarsest, same look-ahead.
- **Licensed GICS.** Out of scope.
- **A custom text- or return-based classification.** A research project in itself; could
  enter later as a new model version.
- **Raw two-digit SIC groups.** Rejected: many groups are too thin, and the Fama-French
  grouping is a documented standard built for this use.

## Amendment 2026-12-03: what building the industry step fixed

Written when the engine was built (milestone M4). R-IDs: R1, R2, R6.

1. **The maps are fu's files.** fafnir also stores a SIC-to-Fama-French map for its own
   checks; fu does not read it, so the model's map stays under fu's version control and
   in its configuration hash, as decided above.
2. **No published map is committed yet.** French's `Siccodes49` file is to be loaded
   from his data library before a model is built on real data. `fu.industries` reads
   that format; the tests use a synthetic file in it.
   *2026-12-16:* committed as `maps/siccodes49.txt`, byte for byte (sha256
   `5d0c29b0…c24827f`, downloaded 2026-12-11), the file fafnir loaded as `ff49-v1` and
   the census read on the host; provenance in `maps/README.md`. The tests still use the
   synthetic file, except one that pins the committed file's hash.
3. **Thin, exactly:** fewer than 20 ESTU names on more than 5% of review dates. The
   thinnest (lowest median count) is merged first. The neighbour order is model data
   that the build requires; an industry with no standing neighbour is refused, never
   merged by a guess.
4. **An interval with no usable code** makes the security unclassified from its start;
   the previous code is not carried on.
5. **The interval's end is never read.** The code in force on a date is that of the
   latest interval starting on or before it.

## Amendment 2026-12-13: the census the map is built from

Written when the build was given its tools (0.13.0), before the pilot. R-IDs: R1, R2, R6.

1. **The counts are the engine's.** `fu industries census` runs the engine's reads and
   ESTU rule one calendar month at a time, carrying the ESTU state, through the same
   function the engine uses (`fu.exposures.chunk_inputs`). The count for an industry on a
   review date is the number of ESTU members whose code falls in it. Which model industry
   a code is merged into does not change who is eligible (every code maps to one), so the
   counts do not depend on the map they build.
2. **Review dates** are the ESTU's: the last session of each month, once a full trading
   window lies before it. The thin rule of the 2026-12-03 amendment is judged over the
   census's range, which for the first model version is the whole history from its start.
3. **The coverage the M0b gate asks for** (fafnir's roadmap: 95% of ESTU market cap with a
   `filed` or `carried_back` interval on every month-end from 1999) is measured on the
   ESTU *without* decision 7's condition: the model's ESTU holds only classified names, so
   measured there the share would be 100% by construction. The census follows both
   universes side by side and reports the share and the carried-back part of it.
4. **The neighbour order is a file**, `maps/ff49_neighbours.csv`: every industry and the
   unmapped bucket, each with a fallback, its names checked against the SIC map so a file
   written for another numbering is refused. It is a model decision and is approved by the
   owner before the map it produces is used; the build records every merge.

## Amendment 2026-12-16: the neighbour order approved

The owner approved `maps/ff49_neighbours.csv` on 2026-12-16, with one change from the
draft: Other (49) merges into Util (31) first, then BusSv, Whlsl and the unmapped
bucket. The SIC codes the warehouse maps to Other under ff49-v1 are 4950, 4953, 4955,
4961 and 4991 (sanitary and hazardous-waste services, steam supply and cogeneration),
which sit closer to utilities than to business services. The other rows are as drafted.
The approval covers the order only. The merges it produces are reviewed from
`fu industries build --dry-run` on the census before the map is built and used.

## Amendment 2026-12-17: the unmapped bucket, and the map built

R-IDs: R1, R2, R6.

1. **Unmapped merges into BusSv first**, then Other (it was Other, then BusSv). Decided
   by the owner on 2026-12-17, from the merges the 2026-12-16 amendment asks to be
   reviewed. Other now goes to Util, so the old order carried the unmapped codes there
   too. They are 0900 (fishing, hunting and trapping), 3990 (miscellaneous
   manufacturing), 6189 (asset-backed securities) and 9995 (non-operating shells): none
   is a utility. The bucket holds 2 to 9 ESTU names on a review date, median 4.
2. **The map is built**: `maps/industry_map.csv`, by `fu industries build` from the
   census of 2026-12-14 to 16 (335 review dates, 1999-01 to 2026-11). 24 merges leave
   **26 model industries**, none under 20 ESTU names on any review date (the smallest is
   Hardw, 20 at its lowest). The decision above says about 30: the thin rule gives 26,
   and the rule is the decision. The groups and the files' hashes are in
   `maps/README.md`; `fu industries build` prints the merges.
3. **A model industry keeps the name of the industry the others merged into**, so a
   label can be narrower than its group: Steel holds Gold, Mines and Coal; Meals holds
   Toys and Fun; Clths holds Hshld and Txtls; Food holds Beer, Soda, Smoke and Agric.

## Amendment 2026-12-18: descriptive names for the model industries

R-IDs: R1, R2.

1. **A model industry is named by a label, not by French's short name.** The neighbour
   order gains a fourth column, `label`: the name of the model industry whose group
   stands on that row's industry (the one the others merged into). A row without a label
   keeps French's short name. Decided by the owner on 2026-12-18, replacing item 3 of the
   amendment of 2026-12-17: under it "Steel" held gold, coal and other mining, and
   "Meals" held toys and entertainment, which misled anyone reading an attribution.
2. **The labels are the owner's**, one for each of the 26 standing industries: Metals &
   Mining, Capital Goods, Restaurants & Leisure, Food, Beverages & Tobacco, Apparel &
   Household Goods, Chemicals & Packaging, Business Services, Financial Services & Real
   Estate and Utilities for the merged groups, and French's abbreviations spelled out
   for the rest (Semiconductors, Pharmaceuticals, Oil & Gas and so on; `maps/README.md`).
3. **The groups do not change.** Which industry is thin, the merge order and the
   standing industry of each group are decided before any name is read, so the map has
   the same 26 groups as on 2026-12-17 with new names. Its `industry_map_sha256` and the
   industry factor codes change (`ind_metals_mining` for `ind_steel`). No model version
   was published on the old names.
4. **Two names that give one factor code are refused**, when the order is read and again
   when the map is built: two groups under one code would be one industry factor. A
   name may hold a comma; `industry_map.csv` is written and read as CSV, quoting it.

## Amendment 2026-12-21: version 1's census stands for versions 2 to 4, and the map's look-ahead stated

Written after M9 step 3, the independent audit of 0.27.0 (fu#67, findings R1-1 and R1-2).
R-IDs: R1, R6.

1. **The census on version 1's ESTU stands for versions 2, 3 and 4** (the owner,
   2026-12-21). The map in `maps/industry_map.csv` was built from `fu industries census`
   run with `us_equity_v1@1` (`maps/README.md`). Versions 2 to 4 changed the ESTU only
   at its margin: the filer forms that count as domestic (ADR 0003, amendment 2026-12-20).
   The thin rule judges an industry over 335 review dates and 28 years, so a margin that
   small is not expected to change which industries merge. The census is not re-run for
   them, and their `industry_map_sha256` is version 1's by decision, not by default.
   A later version whose ESTU change could move an industry across the thin rule gets its
   own census, and a different map is a new model version. The difference for version 4
   can be measured without the CLI: `fu.census.industry_census` takes any `ModelConfig`
   (`fu industries census` takes only a built-in model and refuses an `estu` override).
2. **The map is a look-ahead, and it is stated.** Which Fama-French industries are merged
   is decided from ESTU counts over the whole history (decision 4; the 2026-12-13
   amendment, item 2). So a security's model industry in 1999 depends on how many ESTU
   names its industry held after 1999. The Consequences' "no classification look-ahead"
   is about a security's own SIC code, which is point in time from its first filing; it
   is not about the merge. The look-ahead is in the merge rule alone, it is fixed before
   any run, and it is listed in the methodology's known limitations (section 12). The
   leakage test cannot catch it, because the map is an input, not something the engine
   reads by date.

## Amendment 2026-12-22: a review date with no ESTU cap fails the coverage gate

The audit before M9 (fu#67, finding R1-3) found that the M0b gate of the 2026-12-13
amendment, item 3, passed a review date whose ESTU held no cap: the share was NaN, and
`NaN < share` is false. Such a date now fails the gate, and is reported as the lowest
with a share of `null` (0.28.0). The gate that passed on the host on 2026-12-16 had no
such date (its lowest share was 0.99876), so its result stands.

