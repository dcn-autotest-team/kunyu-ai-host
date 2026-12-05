"""Baseline + A/B bench: how late the host notices that playback ended.

Production path measures the real detector
``host.brain.MeetingHost._wait_speaking_done_inner`` (no edits) against a scripted
``/is_speaking`` timeline served over local HTTP, so the numbers come from the
same code that runs on 8010.

Candidate path models an event-driven detector: LiveTalking emits
``{"status": "end"}`` on the true->false output transition, the host waits
``confirm_window`` (same 0.5 s underrun guard the two-false-poll rule already
gives) and then re-checks once with /is_speaking.

Wall-clock by design (the production algorithm sleeps 2.5 s + 0.5 s*N per line).
Run with the deployed venv:
    D:/agent/livetalking-demo/LiveTalking/.venv/Scripts/python.exe scripts/bench_speech_end.py
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests

from host import brain as brain_mod

SETTLE_S = 2.5          # brain: first /is_speaking poll waits this long
CONFIRM_WINDOW_S = 0.5  # brain: two false polls 0.5 s apart == 0.5 s silence


class Timeline:
    """Playback schedule relative to the /human post (t0), from tts_underrun2.json."""

    def __init__(self, start_at, end_at, gaps=()):
        self.start_at = float(start_at)
        self.end_at = float(end_at)
        self.gaps = [(float(a), float(b)) for a, b in gaps]

    def speaking(self, elapsed):
        if not (self.start_at <= elapsed < self.end_at):
            return False
        return not any(a <= elapsed < b for a, b in self.gaps)


class ProbeServer(ThreadingHTTPServer):
    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/is_speaking":
            self.send_error(404)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            sessionid = json.loads(body or b"{}").get("sessionid", "")
        except ValueError:
            sessionid = ""
        elapsed = time.time() - self.server.t0
        value = self.server.timeline.speaking(elapsed)
        with self.server.lock:
            self.server.probes.append((round(elapsed, 3), value))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"code": 0, "msg": "ok", "data": value}).encode())

    def log_message(self, *args):
        pass


def start_fake_server(timeline):
    server = ProbeServer(("127.0.0.1", 0), _Handler)
    server.timeline = timeline
    server.t0 = time.time()
    server.probes = []
    server.lock = threading.Lock()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def probe(server):
    r = requests.post(
        f"http://127.0.0.1:{server.server_address[1]}/is_speaking",
        json={"sessionid": "bench"},
        timeout=3,
    )
    return bool(r.json().get("data"))


def _stub_host():
    # Only fields _wait_speaking_done_inner touches; floor_v2 stays off so the
    # measured path is exactly the one deployed without HOST_FLOOR_V2.
    return SimpleNamespace(
        sessionid="bench",
        _speech_stop=threading.Event(),
        floor_v2=False,
        floor=None,
    )


def run_poll(timeline, overrides=None):
    """Run the production detector; ``overrides`` retunes its cadence constants."""
    server = start_fake_server(timeline)
    old_server = brain_mod.SERVER
    brain_mod.SERVER = f"http://127.0.0.1:{server.server_address[1]}"
    host = _stub_host()
    saved = {k: getattr(brain_mod, k) for k in (overrides or {})}
    for key, value in (overrides or {}).items():
        setattr(brain_mod, key, value)
    t0 = server.t0 = time.time()
    try:
        brain_mod.MeetingHost._wait_speaking_done_inner(host, "bench")
    finally:
        t_ret = time.time()
        brain_mod.SERVER = old_server
        for key, value in saved.items():
            setattr(brain_mod, key, value)
        server.shutdown()
    with server.lock:
        probes = list(server.probes)
    return _result(timeline, t0, t_ret, probes)


def detect_by_event(server, start_event, end_event, stop_event,
                    confirm_window=CONFIRM_WINDOW_S,
                    first_start_timeout=SETTLE_S + 4.0, timeout=60.0):
    """Candidate detector: core pushes silence->speech / speech->silence events.

    1) wait for the start event (same 6.5 s budget as the poll path's no-start
       give-up), 2) on each end event confirm ``confirm_window`` of silence with
       one /is_speaking probe -- probe saying "speaking" means a TTS underrun
       gap, so keep waiting for the next end event.
    """
    t_first = time.time()
    while time.time() - t_first < first_start_timeout:
        if stop_event.is_set():
            return "stop"
        if start_event.wait(0.1):
            break
    else:
        return "no_start"

    start = time.time()
    while time.time() - start < timeout:
        if stop_event.is_set():
            return "stop"
        if end_event.wait(0.1):
            end_event.clear()
            if stop_event.wait(confirm_window):
                return "stop"
            if probe(server) is False:
                return "end"
    return "timeout"


def run_event(timeline):
    """Run the candidate detector; core-side event is faked from the timeline."""
    server = start_fake_server(timeline)
    host = _stub_host()
    start_event = threading.Event()
    end_event = threading.Event()
    stop_pump = threading.Event()
    t0 = server.t0 = time.time()

    def pump():
        prev = False
        while not stop_pump.is_set():
            cur = timeline.speaking(time.time() - t0)
            if cur and not prev:
                start_event.set()
            elif prev and not cur:
                end_event.set()
            prev = cur
            time.sleep(0.01)

    threading.Thread(target=pump, daemon=True).start()
    try:
        detect_by_event(server, start_event, end_event, host._speech_stop)
    finally:
        t_ret = time.time()
        stop_pump.set()
        server.shutdown()
    with server.lock:
        probes = list(server.probes)
    return _result(timeline, t0, t_ret, probes)


def _result(timeline, t0, t_ret, probes):
    playback_end = t0 + timeline.end_at
    return {
        "return_at": round(t_ret - t0, 3),
        "lag_s": round(t_ret - playback_end, 3),
        "early_end": t_ret < playback_end,
        "probes": len(probes),
    }


SCENARIOS = [
    # first_block_sec / audio_sec from tts_underrun2.json (kuntai chain on 8010)
    ("short ack: first 1.98s + 0.6s audio", Timeline(1.98, 2.58)),
    ("fast short: ends at 2.0s (< 2.5s gate)", Timeline(1.0, 2.0)),
    ("typical 3.9s audio (first block 2.23s)", Timeline(2.23, 6.13)),
    ("typical, 0.25s later phase", Timeline(2.23, 6.38)),
    ("typical, 0.5s later phase", Timeline(2.23, 6.63)),
    ("long 6.5s audio (first block 2.37s)", Timeline(2.37, 8.87)),
    ("underrun gap 0.6s inside 3.9s line", Timeline(2.23, 6.13, gaps=[(4.0, 4.6)])),
]


def _stats(values):
    values = sorted(values)
    n = len(values)
    return {
        "n": n,
        "min": round(values[0], 3),
        "p50": round(values[n // 2], 3),
        "p95": round(values[min(n - 1, int(n * 0.95))], 3),
        "max": round(values[-1], 3),
    }


def sweep():
    """Same 3.9 s line, 10 end phases across one 0.5 s poll period: distribution, not anecdotes."""
    phases = [round(6.13 + i * 0.05, 3) for i in range(10)]
    poll_lags, event_lags, poll_probes = [], [], []
    for end_at in phases:
        timeline = Timeline(2.23, end_at)
        poll = run_poll(timeline)
        event = run_event(timeline)
        poll_lags.append(poll["lag_s"])
        event_lags.append(event["lag_s"])
        poll_probes.append(poll["probes"])
        print(f"phase end={end_at:.2f}s  poll={poll['lag_s']:.2f}s  event={event['lag_s']:.2f}s",
              flush=True)
    print("poll ", json.dumps(_stats(poll_lags), ensure_ascii=False))
    print("event", json.dumps(_stats(event_lags), ensure_ascii=False))
    print("probes/line: poll mean", round(sum(poll_probes) / len(poll_probes), 1),
          "event 1")


def main():
    if "--sweep" in sys.argv:
        sweep()
        return
    print(f"poll: settle={SETTLE_S}s / poll interval 0.5s / confirm 2; event confirm={CONFIRM_WINDOW_S}s")
    header = (f"{'scenario':40s} {'poll 2.5s':>9s} {'poll 1.5s':>9s} {'event':>7s}"
              f" {'probes 2.5':>10s} {'probes 1.5':>10s} {'probes ev':>9s}")
    print(header)
    print("-" * len(header))
    rows = []
    for name, timeline in SCENARIOS:
        poll = run_poll(timeline)
        fast = run_poll(timeline, {"SETTLE_SECONDS": 1.5})
        event = run_event(timeline)
        rows.append({"scenario": name, "poll": poll, "poll_settle_1_5": fast, "event": event})
        flag = " EARLY-END" if poll["early_end"] or fast["early_end"] or event["early_end"] else ""
        print(f"{name:40s} {poll['lag_s']:>8.2f}s {fast['lag_s']:>8.2f}s {event['lag_s']:>6.2f}s"
              f" {poll['probes']:>10d} {fast['probes']:>10d} {event['probes']:>9d}{flag}")
    print()
    print(json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    main()
