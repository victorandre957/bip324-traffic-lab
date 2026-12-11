#!/bin/bash
set -euo pipefail

until TORDA_IP="$(dig +short "${TORDA_HOST}" | head -n 1)" && [ -n "${TORDA_IP}" ]; do
  echo "[tor-relay] waiting for DNS: ${TORDA_HOST}"
  sleep 2
done

IP_ADDR="$(ip addr show eth0 | grep "inet\b" | awk '{print $2}' | cut -d/ -f1)"

# Each relay needs its own identity, never the identity baked into the image.
install -d -o debian-tor -g debian-tor /tmp/lab-tor-relay

cat >/tmp/torrc <<EOF
Log notice stdout
NumCPUs 1
DataDirectory /tmp/lab-tor-relay
RunAsDaemon 0
DataDirectoryGroupReadable 1
ORPort ${TOR_RELAY_PORT} IPv4Only
Address ${IP_ADDR}
DirAuthority orport=${TOR_OR_PORT} no-v2 v3ident=${TOR_V3_IDENTITY} ${TORDA_IP}:${TOR_DIR_PORT} ${TOR_FINGERPRINT}
ExitPolicyRejectPrivate 0
ExitPolicyRejectLocalInterfaces 0
ExitPolicy accept *:*
TestingTorNetwork 1
EnforceDistinctSubnets 0
ClientRejectInternalAddresses 0
ClientDNSRejectInternalAddresses 0
ClientUseIPv6 0
ClientUseIPv4 1
AssumeReachable 1
PathsNeededToBuildCircuits 0.25
TestingDirAuthVoteExit *
TestingDirAuthVoteHSDir *
V3AuthNIntervalsValid 2
MaxMemInQueues 256 Mbytes
BridgeRecordUsageByCountry 0
DirReqStatistics 0
ExtraInfoStatistics 0
HiddenServiceStatistics 0
OverloadStatistics 0
PaddingStatistics 0
ConstrainedSockets 1
ConstrainedSockSize 8192 Bytes
EOF

cat /tmp/torrc
su -s /bin/sh debian-tor -c 'tor -f /tmp/torrc'
