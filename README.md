# BIP324 Traffic Lab

Warnet lab for generating controlled Bitcoin P2P v2/BIP324 packet captures.

This project creates PCAPs, Bitcoin Core logs, IP maps, and reproducibility
metadata. It does not analyze captures. Analysis remains a separate step in
`bip324-traffic-analysis`.

See [Capture methodology](docs/capture-methodology.md) for the experiment
boundary, traffic roles, labeling artifacts, and known limitations.

## Scenario

The default scenario contains:

- five Bitcoin regtest nodes using P2P v2;
- sparse connections, delayed joins, and different traffic roles;
- configurable transaction and block load;
- deterministic delay, jitter, and optional packet loss;
- HTTP, HTTPS, Tor, obfs4-shaped, BitTorrent, and UDP noise;
- one passive bridge-interface sniffer.

Node profiles and noise settings are stored in `metadata.json`. They are lab
inputs and must not be used by passive detection.

## Requirements

- Python 3.11 or newer;
- `kubectl` and `helm`;
- a running Kubernetes cluster, such as Minikube;
- Warnet cloned as `../warnet`;
- Bitcoin Core available in `../bitcoin`.

Expected layout:

```text
folder/
  bitcoin/
  bip324-traffic-lab/
  warnet/
```

## Setup

From `folder/`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e warnet
warnet setup
```

Build and load the Bitcoin image:

```bash
bip324-traffic-lab/scripts/build_bitcoin_image.sh
minikube image load bip324-traffic-lab-bitcoin:28.1.0-decoy
```

Build and load the image used by the BitTorrent noise pair. Building it before
capture prevents dependency downloads from contaminating the PCAP:

```bash
bip324-traffic-lab/scripts/build_noise_image.sh
minikube image load bip324-traffic-lab-torrent:2.0.11
```

For Kind, replace the last command with:

```bash
kind load docker-image bip324-traffic-lab-bitcoin:28.1.0-decoy
```

## Run

Example 15-minute run with a fixed seed and larger blocks:

```bash
bip324-traffic-lab/scripts/run_simulation.sh 15 \
  --block-profile mainnet-like \
  --seed mainnet-like-01
```

Shorter default run:

```bash
python bip324-traffic-lab/scripts/run_simulation.py 10
```

Enable short, medium, and long-lived Bitcoin connection sessions when collecting
data for supervised models:

```bash
python bip324-traffic-lab/scripts/run_simulation.py 30 \
  --connection-churn \
  --block-profile mainnet-like \
  --seed ml-training-001
```

Transient sessions vary the Core connection role (`outbound-full-relay`,
`block-relay-only`, `addr-fetch`, and `feeler`) and include both v2 and v1
transport. Persistent topology edges remain v2 so block and transaction traffic
can continue while transient peers come and go.

Collect at least three independent runs so an entire run can be held out during
evaluation:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 5 --duration 30
```

The batch command uses a different seed for every capture and rotates through
the three block profiles by default. Each run remains a separate artifact and
can therefore be held out during model evaluation.

For the planned 20-run experiment:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 20 \
  --duration 30 \
  --seed-prefix ml-clean \
  --noise-profile background-heavy \
  --block-profile mixed
```

This takes at least ten hours because runs are deliberately collected one at a
time. Sequential collection avoids overlapping clusters and mixed labels.
If a run fails, the batch reports the failed seed. Resume from that suffix with
`--start-index`; completed run directories are left untouched.

Training captures use `--noise-profile background-heavy` by default: sixteen HTTPS,
four HTTP, and two obfs4-shaped clients, plus the existing Tor, torrent, and UDP
generators. A single run can also use this profile:

```bash
python bip324-traffic-lab/scripts/run_simulation.py 30 \
  --connection-churn --noise-profile background-heavy --seed pilot-001
```

`--noise-profile baseline` keeps one client per HTTP, HTTPS, and obfs4-shaped
generator. The profile is recorded in `metadata.json`. These client counts
increase background traffic but do not enforce a percentage of bytes or flows;
check the observed protocol mix in the PCAP before collecting a full batch.
The synthetic mix is not a measured Internet traffic distribution.

Available block profiles:

| Profile | Intended use |
| --- | --- |
| `small` | quick checks |
| `medium` | default workload |
| `mainnet-like` | larger synthetic blocks |

These are workload targets, not guarantees about final serialized block size.

## Output

Each run creates:

```text
bip324-traffic-lab/results/run-YYYYMMDDHHMMSS/
  isp-capture.pcap
  tank-0001-debug.log
  ...
  tank-0005-debug.log
  ip-map.txt
  metadata.json
  connection-events.jsonl
  tcpdump-stats.log
  capture-environment.txt
  noise-generator-*.log
```

`connection-events.jsonl` contains the requested and observed lifecycle of each
transient Bitcoin connection. It is intended for labeling and validation, not
as a passive model feature. Noise logs provide an audit trail but do not need
protocol-specific labels for binary Bitcoin traffic experiments.

The obfs4 client starts after the initial Bitcoin setup so its connection should
fall inside the useful validation interval. The runner records the actual
startup order in `metadata.json`.

## Reproducibility

`--seed` fixes generated payloads and configured pseudo-random choices. Exact
PCAP bytes can still differ because Kubernetes scheduling and packet timing are
not fully deterministic.

## Tests

The unit tests do not require a running cluster:

```bash
python -m unittest discover -s tests -v
python -m py_compile scripts/*.py plugins/noise-generator/charts/noise-generator/scripts/*.py
helm lint plugins/noise-generator/charts/noise-generator
```
