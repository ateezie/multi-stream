"""Local multistream relay: OBS streams once to this PC, ffmpeg copies it to every enabled destination."""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

LISTEN_URL = "rtmp://127.0.0.1:1935/live"
CONFIG = Path(__file__).with_name("relay_config.json")
SLAVE_FAILED = re.compile(r"Slave muxer #(\d+) failed")


def load_destinations(path=CONFIG):
    if not path.exists():
        sys.exit(f"Missing {path.name}. Copy relay_config.example.json to {path.name} and add your stream keys.")
    dests = [d for d in json.loads(path.read_text(encoding="utf-8"))["destinations"] if d.get("enabled")]
    for d in dests:
        if not d.get("server") or not d.get("stream_key") or "YOUR_" in d["stream_key"]:
            sys.exit(f"Destination '{d.get('name')}' is enabled but has no real server/stream_key.")
        if "|" in d["stream_key"]:
            sys.exit(f"Destination '{d['name']}': stream key contains '|', which ffmpeg tee cannot handle.")
    if not dests:
        sys.exit("No enabled destinations in relay_config.json.")
    return dests


def mask(text, keys):
    for k in keys:
        text = text.replace(k, "****")
    return text


def build_cmd(dests):
    urls = "|".join(f"[f=flv:onfail=ignore]{d['server'].rstrip('/')}/{d['stream_key']}" for d in dests)
    return ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-listen", "1", "-timeout", "-1",
            "-i", LISTEN_URL, "-map", "0", "-c", "copy", "-f", "tee", urls]


def run_once(dests):
    """One OBS session: wait for OBS, relay until it stops. Returns ffmpeg exit code."""
    keys = [d["stream_key"] for d in dests]
    failed = set()
    proc = subprocess.Popen(build_cmd(dests), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        for line in proc.stderr:
            line = mask(line.rstrip(), keys)
            if line.startswith("Input #0"):
                print("OBS connected, opening destinations...")
            elif m := SLAVE_FAILED.search(line):
                i = int(m.group(1))
                failed.add(i)
                print(f"  [FAILED]    {dests[i]['name']}: {line.split(': ', 1)[-1]}")
            elif line.startswith("Output #0"):
                for i, d in enumerate(dests):
                    if i not in failed:
                        print(f"  [CONNECTED] {d['name']}")
            elif "rror" in line and "Unexpected stream" not in line and "Error during demuxing" not in line and "Slave '" not in line:
                print("  ffmpeg:", line)
        return proc.wait()
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()


def main():
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found. Install it with: winget install Gyan.FFmpeg  (then open a new window)")
    dests = load_destinations()
    print("Destinations:", ", ".join(d['name'] for d in dests))
    print(f"OBS > Settings > Stream: Service = Custom, Server = {LISTEN_URL}, Stream Key = anything")
    print("Press Ctrl+C to quit.\n")
    try:
        while True:
            print("Waiting for OBS to start streaming...")
            started = time.time()
            code = run_once(dests)
            print(f"OBS stream ended (ffmpeg exit {code}). Re-arming.\n")
            if time.time() - started < 3:  # ffmpeg died instantly, e.g. port 1935 in use
                time.sleep(3)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
