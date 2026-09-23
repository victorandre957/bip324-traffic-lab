# Capture methodology

## Purpose

The lab creates controlled packet captures for testing passive BIP324 traffic
analysis. It is designed to answer whether packet sizes, directions, and timing
contain useful evidence after message contents are encrypted.

It is not a mainnet emulator and does not establish how an Internet observer
would perform against arbitrary Bitcoin nodes.

## Experiment boundary

The sniffer observes the Kubernetes bridge interface. It does not connect to a
Bitcoin node, request peer information, decrypt BIP324, or use Bitcoin Core logs
while capturing traffic.

Each run writes two distinct classes of artifacts:

| Class | Artifacts | Use |
| --- | --- | --- |
| Passive observations | `isp-capture.pcap`, capture environment, tcpdump statistics | Detector and model features |
| Validation records | Bitcoin Core logs, connection events, metadata, noise logs | Labels, audit, and reproducibility only |

The downstream analysis and model must preserve this separation.

## Bitcoin traffic

Five regtest nodes use a sparse topology with delayed joins. Their roles include
a miner, heavy and light transaction senders, a bursty sender, and a quiet
peer. Delay, jitter, and limited packet loss differ by node.

Optional connection churn creates transient sessions with:

- v1 and v2 transport;
- outbound full relay, block relay only, addr-fetch, and feeler roles;
- very short, short, medium, and long lifetimes;
- independent connection and disconnection timestamps.

Block profiles vary the number and size of transactions loaded into the mempool
before mining. The `mainnet-like` name describes a workload target, not a claim
that the resulting block distribution reproduces mainnet.

## Background traffic

The noise chart produces HTTP, HTTPS, Tor, obfs4-shaped, BitTorrent, and UDP
streaming traffic. The generators are intentionally local so captures do not
depend on external services.

`background-heavy` starts sixteen HTTPS clients, four HTTP clients, and two
obfs4-shaped clients. Tor, BitTorrent, and UDP use their own generators. These
counts were calibrated to keep Bitcoin traffic in the minority during the
third pilot, but they do not guarantee fixed byte or flow percentages.

The BitTorrent image contains libtorrent before capture begins. This prevents
package downloads from contaminating the PCAP. Tor uses a private local
directory and relay path; it does not send the experiment through the public
Tor network.

## Timing and seeds

One top-level seed derives component-specific seeds for Bitcoin traffic and
every noise generator. The seed controls generated payloads and configured
pseudo-random choices. Kubernetes scheduling, process startup, TCP behavior,
and packet timing remain nondeterministic.

For supervised evaluation, each run must have a unique seed and remain a
separate train, validation, or test unit. Packet windows from one run must not
be split between training and test data.

## Capture quality checks

Before accepting a run:

1. `metadata.json` must report `status: finished`.
2. `tcpdump-stats.log` must show no dropped packets.
3. Bitcoin transient connections must include observed connection events.
4. Tor must complete its local circuit and SOCKS requests without failures.
5. BitTorrent must transfer data without downloading dependencies at runtime.
6. The observed protocol mix must be measured from the PCAP rather than assumed
   from configured client counts.

## Known limitations

- The topology, node count, Bitcoin Core build, and Kubernetes environment are
  stable across runs.
- Synthetic traffic generators can expose repeated signatures.
- Regtest block production is faster than mainnet and is intentionally varied
  for sample collection.
- obfs4-shaped traffic reproduces encrypted burst behavior but is not a full
  public obfs4 deployment.
- Metadata records intended behavior; the PCAP remains the source for what was
  actually observed.
