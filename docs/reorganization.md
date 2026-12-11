# Source layout cleanup — 2026-12-09

## What changed

- The former 2,000+ line controller was separated into lifecycle, workload, RPC,
  sniffer, configuration, command execution and existing supporting modules.
- Helm chart sources moved from nested plugin folders to `deploy/noise` and
  `deploy/capture`. Warnet adapters are in `deploy/hooks`.
- New runs still receive the plugin directory layout Warnet expects; original
  run snapshots are unchanged. The same source conditioner is copied into hooks.
- `scripts/run_simulation.py` and `scripts/run_training_captures.py` delegate to
  package implementations; existing shell commands/imports remain supported.
- Build configuration explicitly packages only `src/bip324_traffic_lab`, avoiding
  accidental inclusion of result folders. Use the existing workspace environment.
- Historical recipes are separated from current documentation. Docker integrations
  are opt-in; a constant-mirroring check was removed and tiny batch checks grouped.

## Review before replacing main

The checkout already contained research changes before this cleanup. Review the
combined diff, including new source/chart files and earlier uncommitted fixes;
do not discard those fixes merely because old paths appear deleted.

Run the local contract suite and render checks. Then perform one fresh capture
with a new prefix/output directory before a long campaign, because a full Warnet
capture was deliberately not launched during cleanup. Existing batch seed labels,
random seeds, completed datasets, PCAPs and checkpoint files are not migrated,
renamed or removed. No commit, merge, push or replacement of a remote branch is
performed automatically.

## Completed checks

72 default local checks passed; the two Docker integrations remain explicitly opt-in and were not run. RPC and workload class ASTs match the pre-cleanup working tree. Legacy script and installed-package CLI help both work.

Across the three repositories, 11,314 pre-existing data/model/notebook/artifact files were checked unchanged by size and modification time. Editable installs use the existing root `.venv`. A real Warnet capture was not launched; verify one fresh run before relying on the reorganized deployment for a long campaign.
