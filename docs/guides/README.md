# Usage guides

How to use fu, with examples you can run from a checkout. They run on the golden
fixture (about 50 made-up securities, 2019 and 2020), so they need no warehouse.

| Guide | Read it to |
|---|---|
| [Running the model](running.md) | compute exposures and factor returns, continue a run, reproduce one |
| [Reading diagnostics](diagnostics.md) | tell a defect from an unusual market day, and find what breached |
| [Attribution, risk and exposures](analysis.md) | explain a portfolio's return and risk from Python |

Read them in that order: the second and third continue from the runs the first one
makes. `tests/test_guides.py` runs every `bash` and `python` block, in that order, so an
example that stops working fails CI. Blocks marked `sh` are for the warehouse host and
are not run by the test.

Other tasks have their own pages:

- adding or retiring a factor, making a model version: the [runbooks](../runbooks/);
- what each number means and how it is computed: the [methodology](../methodology.md);
- the files a run writes: fafnir's
  [schemas](https://github.com/rtrimble13/fafnir/blob/main/doc/schemas/README.md) and its
  data dictionary's section on
  [the factor store](https://github.com/rtrimble13/fafnir/blob/main/doc/data_dictionary.md#the-factor-store-parquet-files-under-factor-store_dir);
- reading factor data that is already in the warehouse, without fu: `duk factor`, in
  [fafnir's `duk.md`](https://github.com/rtrimble13/fafnir/blob/main/doc/duk.md#factor--the-factor-api).
