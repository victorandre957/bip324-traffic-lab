import os
import random
import shutil
import time
import urllib.request
from pathlib import Path

import libtorrent as lt
from noise_metrics import emit


SERVER = os.environ["SERVER"]
PORT = int(os.environ["PORT"])
METADATA_PORT = int(os.environ["METADATA_PORT"])
CONNECTIONS = int(os.environ["CONNECTIONS"])
PAUSE_MIN_SEC = float(os.environ["PAUSE_MIN_SEC"])
PAUSE_MAX_SEC = float(os.environ["PAUSE_MAX_SEC"])
RNG = random.Random(os.environ["SEED"])
WORK = Path("/downloads")
TORRENT = WORK / "seed-payload.torrent"


def fetch_torrent():
    WORK.mkdir(parents=True, exist_ok=True)
    url = f"http://{SERVER}:{METADATA_PORT}/seed-payload.torrent"
    print(f"[torrent-client] fetching {url}", flush=True)
    with urllib.request.urlopen(url, timeout=10) as response:
        TORRENT.write_bytes(response.read())


def download_once(index):
    target = WORK / f"run-{index}"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    settings = {
        "listen_interfaces": "0.0.0.0:0",
        "enable_dht": False,
        "enable_lsd": False,
        "enable_upnp": False,
        "enable_natpmp": False,
        "connections_limit": CONNECTIONS + 8,
    }
    session = lt.session(settings)
    info = lt.torrent_info(str(TORRENT))
    handle = session.add_torrent({"ti": info, "save_path": str(target)})
    started = time.time()
    while not handle.status().is_seeding:
        status = handle.status()
        for alert in session.pop_alerts():
            if "error" in alert.what() or "tracker" in alert.what():
                print(f"[torrent-client] {alert.what()}: {alert.message()}", flush=True)
        print(
            f"[torrent-client] run={index} progress={status.progress:.3f} "
            f"down={status.total_download} peers={status.num_peers} "
            f"paused={status.paused} tracker={status.current_tracker or '-'} "
            f"error={status.errc.message() if status.errc else '-'}",
            flush=True,
        )
        if time.time() - started > 180:
            raise TimeoutError("torrent download timed out")
        time.sleep(5)
    emit("bittorrent", received=info.total_size())
    print(f"[torrent-client] run={index} complete", flush=True)
    session.remove_torrent(handle)
    del handle, session
    shutil.rmtree(target)


run_index = 0
while True:
    try:
        if not TORRENT.exists():
            fetch_torrent()
        run_index += 1
        download_once(run_index)
        pause = RNG.uniform(PAUSE_MIN_SEC, PAUSE_MAX_SEC)
        print(f"[torrent-client] pause={pause:.2f}s", flush=True)
        time.sleep(pause)
    except Exception as exception:
        emit("bittorrent", error=exception)
        time.sleep(5)
