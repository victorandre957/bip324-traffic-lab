# Capture methodology — experiment version 2

## Question and observation point

Can passive packet measurements identify Bitcoin v2 flows and events amid mixed
traffic? The full bridge dump is the detector input, without a Bitcoin/port filter.
This explicitly models a global laboratory observer. A real ISP generally cannot
see all peer-to-peer paths, and this setup must not be described as equivalent.

Bitcoin Core logs, connection events, IP maps, namespace names and metadata are
for labels, audit and reproducibility. They must not become model features or an
oracle that filters Bitcoin flows during the primary evaluation. A Bitcoin-only
subset is useful as a secondary diagnostic of event classifiers, not as the
primary mixed-traffic result. Noise should be present from the start of training.

## Timing and workload

The main collection profile is accelerated: exponential inter-block delays with
mean 17 seconds. The separate `mainnet` timing profile uses a mean of 600 seconds.
The latter approximates block-arrival timing under a constant mining rate, not
mainnet topology or its transaction distribution. Bitcoin's difficulty target
corresponds to two weeks per 2,016 blocks: [Bitcoin developer guide](https://developer.bitcoin.org/devguide/block_chain.html).

Measurements start after all five regtest nodes have synchronized and received
funding. Initial mining is outside the PCAP. Workload transactions arrive on an
independent schedule; there is no forced large transaction burst immediately
before mining. Output counts vary within each synthetic load profile. Measured
block weight, serialized size, height and transaction count are exported.
RPC execution and resource contention can delay scheduled work; use observed
intervals rather than assuming configured distributions were achieved.

Payments use the wallet `send` RPC with `options.minconf=1`; the `sendmany`
`minconf` argument is ignored by Core. Before measurement, each sender and the
miner receive a reserve of independent confirmed UTXOs: 2,048 outputs of 0.05 BTC
per wallet with mainnet timing, or 100 with accelerated timing. This avoids long
chains of unconfirmed change exhausting mempool cluster/ancestor limits while
waiting for a block. Funding is synthetic; confirmed-only spending is a workload
constraint, not a model of all mainnet wallets. No recovery blocks are mined
during measurement. Arrivals and mempool limits keep their configured policies.

The pinned Core baseline has a reproducible fee-estimation bug at 252 recipients:
adding a change output crosses the 253-output CompactSize boundary. On the exact
RPC -4 `Internal bug detected: Fee needed > fee paid`, before broadcast, the lab
retries once with `subtract_fee_from_outputs` covering all recipients. Core then
deducts the final fee across their amounts; recipient count and destinations stay
the same, but delivered amounts are slightly smaller. Other RPC errors and
ambiguous transport failures are never retried this way. Successful recoveries
are counted per node in `bitcoin_transaction_workload.fee_shortfall_recoveries_by_node`;
failed retries remain failed payments under the normal acceptance checks.

`metadata.json` records `bitcoin_transaction_workload`, with attempted,
successful and failed payments separately for each mesh/load sender and the last
RPC error. More than 10% failed attempts for any sender/workload rejects the
capture; 24 consecutive wallet failures stop it early. These are generation
health checks, not ML features. Previously collected artifacts are not rewritten.

All five nodes share a kernel, Bitcoin build, topology and a limited set of wallet
behaviors. Five-node regtest cannot reproduce mainnet connectivity, mempool
diversity or transaction mix. The `mainnet-like` load name is a target inherited
from earlier experiments, not a claim of measured distribution matching.

## Noise and Tor

Noise consists of HTTP, HTTPS/TLS 1.2–1.3, private Tor, real libtorrent, synthetic
UDP streaming and obfs4-shaped TCP. HTTP/TLS has short and persistent sessions,
variable sizes and both uploads and downloads, reducing the trivial shortcut of
classifying every long session as Bitcoin. The certificate is regenerated per
Helm release. No external application services are needed during the capture.

The synthetic UDP server sends datagrams of 200–1,400 payload bytes at the chart's
40 ms interval while a session is active. The client sends `hello` periodically to
renew the session. The send clock runs independently of those heartbeats. The old
implementation waited up to one second for a heartbeat before every send, so earlier
captures have a different UDP cadence. Compare the source signatures when mixing runs.

Private Tor uses three relays with independent fresh identities, a directory
authority, explicit private-address allowances and relaxed subnet separation for
the local test network. The previous logs showed no eligible middle hop; two
usable relays are insufficient for the intended three-hop circuits. Bootstrap
alone does not prove useful traffic: every Tor client must complete HTTP transfers
through SOCKS before capture and during measurement. SOCKS replies are read fully,
even when TCP splits them into multiple reads. Tor's specifications distinguish
bootstrap readiness and exit-circuit operation: [Tor path specification](https://spec.torproject.org/path-spec/general-operation.html).

The private Tor flags are specific to this isolated experiment. Services are
headless and resolve directly to pod addresses, avoiding Service NAT legs in the
capture and keeping Tor authority addresses consistent with direct routing.
The obfs4-shaped generator is explicitly not a real obfs4 implementation. QUIC,
HTTP/2, residential NAT, varied client TLS stacks and measured Internet protocol
proportions are not implemented. More traffic volume alone does not imply realism.

## Quality and provenance

A run owns a new namespace and cluster lock. Old laboratory pods cause rejection;
the runner never silently deletes another run. All lab pods and the sniffer must
be on the same node. The sniffer observes the bridge and records snaplen 256,
nanosecond timestamps, offload state, packet counts and kernel drops. Disabling
offloads on that dedicated node helps preserve wire packet sizes; frames beyond
1522 bytes are rejected for review instead of treated as normal Ethernet packets.

A successful status requires all mandatory artifacts, complete PCAP records,
matching tcpdump record count, no kernel drops, at least 95% of requested duration,
no pod restarts, useful noise in the measurement window, and known transport on
observed transient sessions. A family with no application success cannot pass
merely because its pod was Running. There are still limits: application success
and aggregate packet counts do not constitute a full per-protocol PCAP audit.

Metadata records source hashes, configuration, container image IDs, actual Core
version and binary hashes. Source-built images also include their source commit.
Custom decoys are excluded from the default baseline and require an explicit
option and compatible custom image for a separate defense experiment.

The top-level seed fixes configured pseudo-random choices. OS scheduling, Tor
keys, TLS keys, randomized listener ports and transaction identifiers are not
bit-for-bit reproducible. Do not imply that matching seeds produces identical
PCAPs. Never pool different source signatures/image builds without a declared
experimental reason.

## Evaluation design

Keep whole runs separate: 16 training/development runs and four held-out tests.
Freeze the model and thresholds before opening held-out tests or the separate
port-randomization and realistic-timing validation sets. Repeating smaller batches
on different days does not change that separation.

For port randomization, use the custom branch image twice, fixed versus randomized
ports, with matching seeds and workload settings. That isolates configuration
from unrelated build changes. The branch selects a persistent random listener
port at startup; it does not continuously rotate ports. The current ML excludes
ports, so a benefit is an experimental question, not a promised outcome. Losing
flows from a hard-coded 18444 filter is a pipeline artifact, not proof of reduced
passive fingerprintability. Use all-flow extraction for this evaluation.

A positive result in this lab motivates stronger validation and defense studies;
it does not establish general Internet identification performance. Conversely,
a failure on one changed lab profile does not prove a defense robust against an
adaptive observer. Report the scope, errors, positive sample counts and uncertainty.
