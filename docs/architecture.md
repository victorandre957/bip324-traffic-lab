# Architecture and responsibility boundaries

```text
campaign -> simulation -> workload -> node -> bitcoin-cli via kubectl exec
                      -> deploy/hooks + deploy/noise -> background applications
                      -> capture + deploy/capture -> bridge tcpdump
                      -> capture_quality -> accepted/rejected artifacts

PCAP + Core logs + metadata -> traffic-ml preparation -> features/targets -> model
```

`simulation.py` owns lifecycle and cleanup, not RPC implementation or traffic
profiles. `node.py` is the subprocess/RPC boundary. `workload.py` owns Bitcoin
behavior and composes preloaded chains and variable arrival clocks. Configuration
records live in `config.py`; command execution is isolated in `process.py`.

`deploy/noise/scripts/` contains the actual background clients/servers. Tor and
libtorrent use their real implementations; UDP and obfs4-shaped workloads are
synthetic. Helm templates assemble pods/services/ConfigMaps, not ML inputs.
`deploy/hooks/noise-generator/plugin.py` adapts that chart to Warnet's preNetwork
hook. A run receives a self-contained legacy-shaped plugin/chart snapshot and a
copy of `network.py`; the hook never needs to import source from an old capture.

Both noise and sniffer deployments use the per-run chart snapshots, rather than
reading changing source templates midway through a run.

The network conditioner is implemented once in `network.py`. It shapes Bitcoin
containers and background chart pods with one role-independent policy. The
controller confirms shaping before measurement. Defaults remain opt-in exactly as
before; this layout cleanup does not change block intervals, application scripts,
wallet funding, capture duration, node count or feature definitions.

`provenance.py` supplies a stable source inventory to `source_signature()` and the
run source manifest: `src`, `deploy`, wrappers, image definitions and package/config
files. Installation `.egg-info` and bytecode caches are excluded, so reinstalling
the package alone does not change the source identity. Historical signatures are not rewritten.
Do not compare signature bytes across a source-layout change as if no code moved.

## Checks worth keeping

Default checks cover immutable source configuration, complete/failed captures,
seed recovery, namespace lock cleanup, wallet error handling, session truth,
rendered charts, shaping and variable-workload execution. They target failures
that previously wasted long captures or invalidated ground truth.

`tests/integration/` is outside default discovery. It requires an explicit
`BIP324_TEST_BITCOIN_IMAGE` and Docker; opt in with
`../.venv/bin/python -m unittest discover -s tests/integration` from the lab root.
These are bounded Core tests, not a campaign. No integration is started on import
or during package installation.
