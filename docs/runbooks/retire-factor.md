# Runbook: retire a factor

For a person. An agent follows the same steps under the rules of
[`.claude/skills/retire-factor/SKILL.md`](../../.claude/skills/retire-factor/SKILL.md).
Decision: ADR 0009 and its amendment.

Retirement is soft: the factor's registry row, definition, raw history and every run
that used it are kept. Its states and who sets them:
[states](../../.claude/skills/retire-factor/references/states.md).

## Which production version?

```bash
duk factor models          # on the host: the production version of each model
```

## A factor in no published version (research, candidate)

```bash
fu --format json factor retire CODE --registry research/CODE/registry.json \
   --status retired --production-model us_equity_v1@1 --out research/CODE/retire.json
```

Then, on the host (operator): `fafnir factor registry sync research/CODE/retire.json
--dry-run`, then without.

## A factor of the production version

1. A new version without it (see [new-model-version.md](new-model-version.md)):
   ```bash
   fu --format json model new --from us_equity_v1@1 --version 2 --remove CODE \
      --sic-map ... --industry-map ... --out models/us_equity_v1-2.json
   ```
2. Deprecate it, naming that replacement. Its row comes from the production version's
   registry file:
   ```bash
   fu --format json registry export --sic-map ... --industry-map ... \
      --out models/us_equity_v1-1.registry.json
   fu --format json factor retire CODE --registry models/us_equity_v1-1.registry.json \
      --status deprecated --production-model us_equity_v1@1 \
      --replacement-model models/us_equity_v1-2.json --out models/CODE-deprecated.json
   ```
   `--status retired` is refused while the factor is in production.
3. Sync, backfill, compare, publish and promote the replacement as for any new version.
4. Once the replacement is production:
   ```bash
   fu --format json factor retire CODE --registry models/CODE-deprecated.json \
      --status retired --production-model models/us_equity_v1-2.json \
      --out models/CODE-retired.json
   ```
   and sync it.

Do not sync an older version's registry file again afterwards: it lists every factor of
that version as `active`.

## Hard purge

Not fu's. `fu factor retire --purge` exits 2 and says this. fafnir never deletes a
factor's registry row. A model version's security-level files, once that version is
neither production nor the one before it, are removed by the operator:

```bash
fafnir factor purge --model us_equity_v1 --version 1 --dry-run
fafnir factor purge --model us_equity_v1 --version 1 --yes
```

after the owner has confirmed. Factor returns, covariances, index levels, diagnostics
and run manifests are small and kept.
