# maps

The model's map files (ADR 0004). They are fu's own, version-controlled, and part of a
model's configuration hash: a model built on them records the sha256 of the SIC file and
a hash of the industry map's rows (`fu.run.industry_map_sha256`).

| File | What it is | State |
|---|---|---|
| `siccodes49.txt` | Kenneth French's SIC-to-Fama-French-49 definitions, his `Siccodes49.txt` | Published file, committed 2026-12-16 |
| `ff49_neighbours.csv` | The order thin industries merge in (`fu industries build`) | **Approved** by the owner, 2026-12-16 (#39), with Unmapped into BusSv first since 2026-12-17 (ADR 0004, amendments 2026-12-16 and 2026-12-17) |
| `industry_map.csv` | The model industries, built from the census and the neighbour order | **Built** 2026-12-17: 26 industries; relabelled 2026-12-18 with the owner's names (same groups) |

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

- **`industry_map_sha256`:** `a5cfec7f2ee44532152bb80518de62dbc81c31644da77a200e673034304c5c1e`,
  the value a model's configuration records (a hash of the map's rows, not of the file's
  bytes), pinned in `tests/test_census.py`. The file's own sha256 is
  `08981947d50b0aaf7c5a3253453bcc57c18883530ff2dbeaa5e0745c1d440664`.
- **Census:** `fu industries census`, fu 0.14.0 (67cea7a), model `us_equity_v1@1`, 335
  review dates from 1999-01 to 2026-11, run on the warehouse host 2026-12-14 to 16;
  kept there in `/srv/fafnir-m0b/census-20261214b`. sha256 of `census.json`:
  `4efa7c0249e43251d8da0d351b195ccbcc4f94f1a860e98b2986e8f2a1b861f7`.
  It stands for versions 2 to 4, whose ESTU differs from version 1's only in the filer
  forms (the owner, 2026-12-21; ADR 0004, amendment 2026-12-21).
- **Neighbour order:** `ff49_neighbours.csv` as committed with the map. Its `label`
  column names each group by the industry it stands on (ADR 0004, amendment
  2026-12-18); a name with a comma is quoted, as CSV quotes it.
- **Rebuild it** (the same inputs give the same file):

```bash
fu --format json industries build --census DIR --neighbours maps/ff49_neighbours.csv \
   --sic-map maps/siccodes49.txt --out maps/industry_map.csv
```

The 26 industries. Names are ESTU names per review date; "lowest" is the fewest on any.

| Model industry | Factor code | Holds (Fama-French 49; the first is the one it stands on) | Median names | Lowest |
|---|---|---|---|---|
| Apparel & Household Goods | `ind_apparel_household_goods` | Clths, Hshld, Txtls | 57 | 33 |
| Autos & Parts | `ind_autos_parts` | Autos | 35 | 21 |
| Banks | `ind_banks` | Banks | 156 | 129 |
| Building Materials | `ind_building_materials` | BldMt | 32 | 22 |
| Business Services | `ind_business_services` | BusSv, Unmapped, Books, PerSv | 184 | 113 |
| Capital Goods | `ind_capital_goods` | Mach, FabPr, ElcEq, Aero, Ships, Guns | 113 | 97 |
| Chemicals & Packaging | `ind_chemicals_packaging` | Chems, Rubbr, Paper, Boxes | 92 | 55 |
| Computer Hardware | `ind_computer_hardware` | Hardw | 34 | 20 |
| Construction | `ind_construction` | Cnstr | 30 | 24 |
| Financial Services & Real Estate | `ind_financial_services_real_estate` | Fin, RlEst | 189 | 141 |
| Food, Beverages & Tobacco | `ind_food_beverages_tobacco` | Food, Agric, Soda, Beer, Smoke | 54 | 38 |
| Health Care Services | `ind_health_care_services` | Hlth | 33 | 26 |
| Insurance | `ind_insurance` | Insur | 101 | 77 |
| Lab & Measuring Equipment | `ind_lab_measuring_equipment` | LabEq | 37 | 29 |
| Medical Equipment | `ind_medical_equipment` | MedEq | 52 | 39 |
| Metals & Mining | `ind_metals_mining` | Steel, Gold, Mines, Coal | 46 | 29 |
| Oil & Gas | `ind_oil_gas` | Oil | 84 | 35 |
| Pharmaceuticals | `ind_pharmaceuticals` | Drugs | 119 | 83 |
| Restaurants & Leisure | `ind_restaurants_leisure` | Meals, Toys, Fun | 72 | 57 |
| Retail | `ind_retail` | Rtail | 118 | 66 |
| Semiconductors | `ind_semiconductors` | Chips | 110 | 67 |
| Software | `ind_software` | Softw | 128 | 103 |
| Telecommunications | `ind_telecommunications` | Telcm | 51 | 21 |
| Transportation | `ind_transportation` | Trans | 60 | 42 |
| Utilities | `ind_utilities` | Util, Other | 100 | 77 |
| Wholesale | `ind_wholesale` | Whlsl | 57 | 35 |
