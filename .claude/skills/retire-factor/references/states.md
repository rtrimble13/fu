# Factor states and who moves them

| State | Meaning | Set by |
|---|---|---|
| research | defined and computable, being explored | `fu factor add` (its registry file) |
| candidate | in a draft model version | `fu model new --add` (the draft's registry file) |
| active | in a published model version | `fu registry export --model-file` of a published file |
| deprecated | in the production version, which a draft without it will replace | `fu factor retire --status deprecated --replacement-model` |
| retired | in no current model version | `fu factor retire --status retired` |

Every change reaches fafnir only through `fafnir factor registry sync <file>`, run by the
operator after its dry run. fu writes files; fafnir's `factor.factor_def.status` is
what readers see.

Model statuses: `draft` and `published` are written by fu's files (`fu model new`,
`fu model publish`); `production` and `superseded` are set only by fafnir
(`fafnir factor promote`). A published version is frozen in fafnir and in its file.

What fu refuses, so that no state is skipped:

- retiring a factor of the production version, unless a replacement without it is given
  (then only `deprecated`);
- a replacement that still has the factor, or was not made from production;
- retiring a factor already retired;
- `--purge`, always (fafnir's purge is by model version: `fafnir factor purge`, level C, authorized by the owner alone).
