# maps

The model's map files (ADR 0004). They are fu's own, version-controlled, and part of a
model's configuration hash: a model built on them records the sha256 of the SIC file and
a hash of the industry map's rows (`fu.run.industry_map_sha256`).

| File | What it is | State |
|---|---|---|
| `siccodes49.txt` | Kenneth French's SIC-to-Fama-French-49 definitions, his `Siccodes49.txt` | Published file, committed 2026-12-16 |
| `ff49_neighbours.csv` | The order thin industries merge in (`fu industries build`) | **Approved** by the owner, 2026-12-16 (#39), with Unmapped into BusSv first since 2026-12-17 (ADR 0004, amendments 2026-12-16 and 2026-12-17) |
| `industry_map.csv` | The model industries, built from the census and the neighbour order | **Built** 2026-12-17: 26 industries |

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

## `industry_map.csv`

Written by `fu industries build`, never by hand. A different map is a new model version.

- **`industry_map_sha256`:** `85143dc780666dad51905b414942e0b00d8f5bee4df6dcc48b2e3d1e91d1c057`,
  the value a model's configuration records (a hash of the map's rows, not of the file's
  bytes), pinned in `tests/test_census.py`. The file's own sha256 is
  `27a7d8d7a5bc6ac9e0e950d7fd15f308ffe9827ee16938b0998ce8a5df6568b9`.
- **Census:** `fu industries census`, fu 0.14.0 (67cea7a), model `us_equity_v1@1`, 335
  review dates from 1999-01 to 2026-11, run on the warehouse host 2026-12-14 to 16;
  kept there in `/srv/fafnir-m0b/census-20261214b`. sha256 of `census.json`:
  `4efa7c0249e43251d8da0d351b195ccbcc4f94f1a860e98b2986e8f2a1b861f7`.
- **Neighbour order:** `ff49_neighbours.csv` as committed with the map.
- **Rebuild it** (the same inputs give the same file):

```bash
fu --format json industries build --census DIR --neighbours maps/ff49_neighbours.csv \
   --sic-map maps/siccodes49.txt --out maps/industry_map.csv
```

The 26 industries. Names are ESTU names per review date; "lowest" is the fewest on any.

| Model industry | Holds (Fama-French 49) | Median names | Lowest |
|---|---|---|---|
| Autos | Autos | 35 | 21 |
| Banks | Banks | 156 | 129 |
| BldMt | BldMt | 32 | 22 |
| BusSv | BusSv, Unmapped, Books, PerSv | 184 | 113 |
| Chems | Chems, Rubbr, Paper, Boxes | 92 | 55 |
| Chips | Chips | 110 | 67 |
| Clths | Clths, Hshld, Txtls | 57 | 33 |
| Cnstr | Cnstr | 30 | 24 |
| Drugs | Drugs | 119 | 83 |
| Fin | Fin, RlEst | 189 | 141 |
| Food | Food, Agric, Soda, Beer, Smoke | 54 | 38 |
| Hardw | Hardw | 34 | 20 |
| Hlth | Hlth | 33 | 26 |
| Insur | Insur | 101 | 77 |
| LabEq | LabEq | 37 | 29 |
| Mach | Mach, FabPr, ElcEq, Aero, Ships, Guns | 113 | 97 |
| Meals | Meals, Toys, Fun | 72 | 57 |
| MedEq | MedEq | 52 | 39 |
| Oil | Oil | 84 | 35 |
| Rtail | Rtail | 118 | 66 |
| Softw | Softw | 128 | 103 |
| Steel | Steel, Gold, Mines, Coal | 46 | 29 |
| Telcm | Telcm | 51 | 21 |
| Trans | Trans | 60 | 42 |
| Util | Util, Other | 100 | 77 |
| Whlsl | Whlsl | 57 | 35 |
