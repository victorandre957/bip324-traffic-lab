# BIP324 Traffic Lab

Generate **mixed network PCAPs and ground truth** for controlled BIP324 research.
The lab runs Bitcoin Core on regtest, HTTP/TLS, private Tor, libtorrent, synthetic
UDP and obfs4-shaped TCP. Warnet/Kubernetes deploy the nodes; Python drives Core
RPC; a bridge sniffer records all supported traffic without filtering Bitcoin ports.

This repository does not prepare ML features or train classifiers. Those stages
belong to `bip324-traffic-ml`; `bip324-traffic-analysis` preserves the old heuristics.

## Start here

Use the existing `fellowship/.venv`; all commands below start in `fellowship`.
Docker, kubectl, Helm, Minikube and the baseline Bitcoin/torrent images must already
be available. Image builds and cluster setup are in the [runbook](docs/runbook-pt.md).

```bash
source .venv/bin/activate
python -m pip install -e ./bip324-traffic-lab

python bip324-traffic-lab/scripts/run_training_captures.py 10 \
  --duration 30 --seed-prefix ml-varied-delay-v2 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile spaced --node-start-profile mixed \
  --steady-state-coverage --network-profile shared-delay-v1 \
  --activity-profile varied-v1 \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 60 \
  --output-dir bip324-traffic-lab/results-training-varied-delay-v2
```

This is an example **new campaign**. Repeat the exact command to resume existing
positions; accepted runs are skipped and random seeds are reused. Keep an existing
campaign's old prefix/output/settings when resuming it. Set `--max-wall-minutes 0`
to run all positions sequentially; individual measurements still last 30 minutes.
The session budget also covers setup/cleanup. A source-layout change needs new
provenance for pending captures; already accepted runs and their artifacts stay intact.

`spaced` mines at 120–180 second intervals. `mixed` starts preloaded and cold nodes;
`varied-v1` overlaps independently varying transaction/load streams. Shared delays
apply the same parameter distribution to Bitcoin and background pods. Neither the
traffic mixture nor its delay distribution is a calibrated replica of mainnet.
Training and test captures use the **same generation rules**; split complete runs
in ML afterwards. `training` permits fitting; it does not mean use every run to fit.

## Where the code is

```text
src/bip324_traffic_lab/  Python implementation
  campaign.py          resumable batches, random seeds, wall-time budget
  simulation.py        preflight -> deployment -> capture -> validation -> cleanup
  workload.py          Bitcoin setup, payments, mining and peer churn
  node.py              Bitcoin Core RPC and wallet operations
  preloaded_chain.py   chain bootstrap and historical block coverage
  variable_activity.py independent arrival clocks
  network.py           common seeded delay/jitter policy
  capture.py           sniffer deployment/readiness
  capture_quality.py   PCAP and application quality checks
  config.py/process.py/errors.py/provenance.py

deploy/noise/          background Helm chart: scripts/, templates/, values.yaml
deploy/capture/        sniffer Helm chart
deploy/hooks/          small Warnet deployment adapters
scripts/               stable command wrappers and image-build helpers
network.yaml           base Bitcoin configuration / Warnet hook reference
node-defaults.yaml     common Bitcoin node settings
docker/                Bitcoin and torrent image definitions
```

Only each generated run's **deployment snapshot** uses Warnet's nested `plugins/`
layout. Source charts are edited directly in `deploy/noise` and `deploy/capture`.
The snapshots and source hashes make previous captures auditable; do not edit them
as the source of the next run. The old script commands remain compatibility wrappers.
Installed equivalents: `bip324-traffic-lab-batch` and `bip324-traffic-lab` (one run).

## What matters in the output

- `isp-capture.pcap`: observations; `tcpdump-stats.log`: capture/drop statistics.
- `metadata.json`, `source-sha256.json`: seed, settings, software and shaping evidence.
- Core logs and connection/transaction/block events: training/evaluation ground truth.
- `capture-quality.json`: whether collection was accepted, with reasons.

Do not delete these automatically after preparation; keep them until you choose
an explicit retention policy. Existing `results*/` folders require no migration.
The ML preparer consumes accepted run directories directly.

## Documentation and checks

- [Architecture and ownership](docs/architecture.md): runtime, charts, adapters, data flow.
- [Operation / troubleshooting](docs/runbook-pt.md): cluster, images, locks, interrupted runs.
- [Shared delay profile](docs/shared-network-profile.md): parameters and limitations.
- [Variable activity](docs/variable-activity.md): asynchronous workload, coverage and limits.
- [Capture methodology](docs/capture-methodology.md): what is observed and validated.
- [Layout migration](docs/reorganization.md): compatibility and review before replacing main.
- `docs/history/`: frozen campaign recipes, not the current workflow.

From `bip324-traffic-lab`, run `../.venv/bin/python -m unittest discover -s tests`.
Default tests use disposable fixtures, mock RPC and local HTTP/TLS; no Kubernetes
scenario or Docker integration is started. Explicit Core/Docker integration tests
live in `tests/integration/`; see the architecture guide. Long captures remain manual.
