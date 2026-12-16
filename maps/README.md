# maps

The model's map files (ADR 0004). They are fu's own, version-controlled, and part of a
model's configuration hash: a model built on them records each file's sha256.

| File | What it is | State |
|---|---|---|
| `siccodes49.txt` | Kenneth French's SIC-to-Fama-French-49 definitions, his `Siccodes49.txt` | Published file, committed 2026-12-16 |
| `ff49_neighbours.csv` | The order thin industries merge in (`fu industries build`) | **Approved** by the owner, 2026-12-16 (#39; ADR 0004, amendment 2026-12-16) |
| `industry_map.csv` | The model industries, built from the census and the neighbour order | Not built yet |

## `siccodes49.txt`

- **Source:** Kenneth R. French's data library, "Detail for 49 Industry Portfolios"
  (<https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_49_ind_port.html>),
  the file `Siccodes49.txt` in `Siccodes49.zip`, downloaded 2026-12-11.
- **sha256:** `5d0c29b0325078ac3a51829840569af2d12eaed537328f979b6c56447c24827f`.
  49 industries, 598 ranges, 5,054 SIC codes.
- **The same file** fafnir loaded as industry map `ff49-v1` (2026-12-11), and the one
  `fu industries census` read on the host for the M0b gate (2026-12-14 to 16).
- **Kept byte for byte**, CRLF line endings included: `.gitattributes` marks it `-text`,
  and `tests/test_census.py` pins its hash. Never re-save it from an editor; a new
  download with a different hash is a new map, and a new model version.
