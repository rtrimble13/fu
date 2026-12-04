# Factor specification (fill in before writing code)

Copy into the pull request description or the ADR draft. Every line is answered; "not
applicable" is an answer, a blank is not.

| Item | Answer |
|---|---|
| Code | lower case, digits and `_`; never a code used before, even by a retired factor |
| Name | as fafnir's registry will show it |
| Family | `style`, `technical` or `fundamental` |
| Definition | the formula, per security and date, with units |
| Descriptors | each one's code and weight (weights sum to 1); new ones marked new |
| Inputs | each one from `fu.library.KNOWN_INPUTS`; none other |
| Lookback | sessions, at most 252 |
| Timing | when each input is known; the value at date t uses nothing after the close of t |
| Fundamentals | by knowledge date (`known_from`), never by period end; the age limits that apply |
| Missing values | what makes the descriptor missing (no history, no statement, zero denominator) |
| Expected sign | and the economic reason for it |
| Overlap | the existing styles it is likely to correlate with; orthogonalized against any? |
| Evaluation | the production version and date range it will be evaluated on |
| Hand check | the security and date whose value the test works by hand from the fixture |

Checks before step 2:

- Does a style already capture it? A candidate that only re-labels an existing style
  will show a high variance inflation and little incremental R²; say so in advance.
- Can the warehouse serve every input over the full history (from 1999-01-04)? If not,
  the factor will be imputed in early years: say from when it is observed.
- Is it computable from point-in-time data alone? A definition that needs a value
  revised later (a restated statement used at its original date) is refused.
