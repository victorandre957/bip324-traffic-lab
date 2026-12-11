# Historical overview (before the layout cleanup)

Use the current README for collection commands and source paths.

# BIP324 Traffic Lab

Controlled Bitcoin P2P v2 captures with mixed background traffic. The lab exports
packet captures and validation records; analysis and ML remain separate projects.

**[Runbook em português: sessões de até uma hora e validação de portas aleatórias](runbook-pt.md)**

**[Validação com atraso e jitter em Bitcoin e tráfego de fundo](shared-network-profile.md)**

**[Atividade variável, sem fases por mensagem: nova coleta para treino e teste](variable-activity.md)**

The default experiment records the complete laboratory bridge without a Bitcoin
or port filter. This is a global synthetic observation point, with more visibility
than a typical ISP. It is not a calibrated replica of mainnet or Internet traffic.

## Requirements

Python 3.11+, Docker, kubectl, Helm, a dedicated single-node Minikube cluster,
Warnet in `../warnet`, and Bitcoin source in `../bitcoin`. Build images from source
revisions, not from potentially stale binaries in `bitcoin/build/bin`.

```bash
# From the parent workspace, with the lab environment active:
python bip324-traffic-lab/scripts/build_bitcoin_image.py \
  --ref 'feat/implement-randomize-ports^' \
  --tag bip324-traffic-lab-bitcoin:31.99.0-baseline --jobs 4
bip324-traffic-lab/scripts/build_noise_image.sh
minikube image load bip324-traffic-lab-bitcoin:31.99.0-baseline
minikube image load bip324-traffic-lab-torrent:2.0.11
```

The build helper archives a committed revision and builds it inside Docker,
without changing the Bitcoin checkout. Image provenance is embedded in the image
and copied into each capture's metadata. The older `build_bitcoin_image.sh` entry
point forwards to this helper and accepts the same flags.

## Collect in resumable sessions

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 20 \
  --duration 20 --seed-prefix ml-v2 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated --max-wall-minutes 60 \
  --output-dir bip324-traffic-lab/results-training-v2
```

Repeat exactly the same command on another day. Accepted seeds are skipped;
failed/incomplete runs do not count. `count` now denotes the size of the requested
seed interval, including completed positions. `--start-index` defaults to one.
Source/configuration mismatches require a new prefix rather than mixing versions.

The wall-time budget includes startup, capture, and cleanup. Admission reserves
ten minutes beyond each measurement; a separate 90-second shutdown grace is
reserved within the hard deadline. A run that reaches the deadline is interrupted
and rejected. SIGKILL/power loss may require explicit cleanup of its namespace
and cluster lock; see the runbook. All scripts stop the batch on failed quality.

## Experimental controls

- **Timing:** `accelerated` uses exponential block intervals with a 17-second
  mean; `mainnet` uses a 600-second mean and slower, longer connection churn.
  Both distribute workload transactions throughout the measurement instead of
  creating a fixed burst immediately before each block.
- **Load:** `small`, `medium`, and `mainnet-like` are synthetic workload settings,
  not guaranteed block sizes. Actual sizes/weights/counts go to `block-events.jsonl`.
- **Noise:** HTTP, HTTPS/TLS, private Tor, real libtorrent, synthetic UDP streaming,
  and obfs4-shaped TCP. Background-heavy uses four HTTP clients, sixteen HTTPS
  clients and two obfs4-shaped clients, plus the other families. HTTP/TLS includes
  short and persistent sessions, downloads, uploads, and varied payload sizes.
- **Transport:** persistent Bitcoin topology and optional churn use v2 across
  several Core connection roles. Only confirmed negotiated transport is
  emitted as `connected`; uncertainty is not promoted to a successful label.
- **Class coverage:** `--coverage-profile` lets lagging v2 nodes join during the
  capture, producing a controlled full-block catch-up scenario. Use a new seed
  prefix and output directory; verify the resulting block labels before training.
- **Ports:** `--p2p-port-mode randomized` sets `port=0` on the custom branch and
  requires `--dataset-purpose validation-only`. Use the same branch image with
  fixed ports as a paired control. Details and commands are in the runbook.
- **Defenses:** custom decoy packets are disabled in the reference configuration.
  `--decoy-packets N` is opt-in and needs an image implementing that custom option;
  the documented parent/randomized-port source images do not implement it.

## Run lifecycle and acceptance

Every run gets a new namespace. A cluster lock serializes global bridge capture;
existing lab pods in any namespace cause an explicit rejection, not broad deletion.
Only the namespace created by this invocation is cleaned up.

Funding, initial block generation and synchronization complete before measurement
in the normal profile. The coverage profile defers synchronization of lagging
nodes until measurement.
Every noise client must report successful application traffic before capture.
The sniffer is pinned to the lab node and starts only after tcpdump is listening.
Offloads are disabled on that dedicated node's interfaces, with state recorded;
oversized frames reject the capture instead of silently training on offload artifacts.

`finished` is written only after required copies and quality checks succeed:
complete Ethernet PCAP, matching tcpdump count, zero kernel drops, sufficient
duration, required logs, no container restarts, useful traffic from every noise
client during measurement, and confirmed churn sessions when enabled. Noise
observations older than the freshness threshold or with over 10% failures fail
acceptance. These checks validate operation, not mainnet representativeness.

## Artifacts

`results-*/run-TIMESTAMP-UNIQUE/` contains the PCAP, five Core logs, noise logs,
`metadata.json`, `capture-quality.json`, `connection-events.jsonl`,
`block-events.jsonl` when a block was mined, `pods.json`, `ip-map.txt`,
`tcpdump-stats.log`, `capture-environment.txt`, source hashes and the exact deployment
configuration. Keep and back up all artifacts; results are ignored by Git.

Logs, IP maps, source/image identities and other lab metadata are validation-only
artifacts, never passive model inputs. The dataset-purpose field documents the
experiment boundary; downstream consumers must also honor that boundary.

## Validation

From this repository:

```bash
python -m unittest discover -s tests -v
python -m py_compile scripts/*.py plugins/noise-generator/charts/noise-generator/scripts/*.py
helm lint plugins/noise-generator/charts/noise-generator
helm lint plugins/isp-sniffer/charts/isp-sniffer
```

Run the two-minute acceptance capture in the runbook before any scientific batch.
A full Kubernetes/Tor/Bitcoin integration run and source-image compilation have
not been executed as part of this update; the user will run the lengthy steps.

See [Capture methodology](capture-methodology.md) for limits and interpretation.
