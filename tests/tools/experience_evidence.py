"""Validate raw E2E-A/B evidence for the fixed web/baseline/meeting.json scenario.

JSON schema version 1:
  schema_version: 1
  evidence_kind: "measured" or "synthetic"
  run_id: nonempty run identifier
  clock: {kind: "monotonic_ns", id: <shared clock identifier>}
  capture_end_ns: end of the run's observation window on that clock
  feed: {clock_id, start_ns, wav_start_ns, http_status}
  transcripts: [{clock_id, id, t_ns, segment_index, text}]
  actions: [{clock_id, id, t_ns, kind, text, final_id}]
  cache_events: [{clock_id, action_id, t_ns, key, outcome: "hit" | "miss"}]
  pcm: {boundary: "webrtc_egress_after_duck", sample_rate_hz, blocks: [
      {clock_id, action_id, t_ns, offset, source: "cache" | "live_tts", samples}]}
  server_log: {clock_id, start_ns, end_ns, session_established_ns, offer_id, events}

Timestamped sources share one clock. A transcript's t_ns is its accepted ASR
final. An action's t_ns is its dispatch, and final_id identifies its triggering
final (null for opening). Capture the cache route at selection, and record PCM
at actual outgoing host audio after silence/mute processing. Each block's t_ns
is the time of its first sample. Supply the observed mono PCM16 samples from
per-line offset zero through the first nonzero sample, including initial silent
blocks. Blocks are in emission order. Idle, guest and mixed audio are outside
this PCM stream. The sample offset within its block gives sub-frame timing.

Server log coverage spans the run. Its in-scope events are {kind, t_ns} using
that log's clock_id. Kinds are wav_feeder_completed (also frames), runner_stopped,
ERROR, and rejecting_offer (also offer_id for the rejected attempt). Successful
and rejected offer IDs identify distinct attempts, including pre-session retries.

The input label records provenance supplied by the collector. The validator
checks the submitted data and its links. Synthetic input requires explicit
opt-in and can produce SYNTHETIC_PASS. The CLI prints JSON and exits 0 for an
accepted result, 1 for a failed validation and 2 for unreadable input or usage.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import unicodedata
from fractions import Fraction
from pathlib import Path

SCHEMA_VERSION = 1
KB_MISS_KEY = "47a7288b23df564c87a7"
KB_MISS_TEXT = "联调验收定在周三 。"

# The fixed scenario in web/baseline/meeting.json. Keep the reference texts and
# windows independent of the collector so it cannot select an easier CER corpus.
_SEGMENTS = (
    (1000, 6664, "后端接口已经完成了百分之八十，剩下的是权限和审计。"),
    (9664, 14104, "下一项的预算谁负责？我们先不要散会。"),
    (18104, 21512, "主持人，请介绍一下今天的议程。"),
    (24112, 26104, "嗯，对。"),
    (26754, 28746, "我补充一个风险。"),
    (33746, 35642, "我说完了。"),
    (48642, 50178, "下一项吧。"),
    (63178, 66082, "主持人，还剩几分钟？"),
    (78082, 81682, "主持人，请问联调验收定在周几？"),
    (114682, 116578, "下一项吧。"),
    (129578, 134162, "我们确认由张伟跟进权限，周三完成验收。"),
    (138162, 141546, "主持人，请介绍一下今天的议程。"),
    (145546, 148042, "停一下，我先说个事。"),
    (152042, 154418, "好，散会吧。"),
)
_ACTIONS = (
    ("opening", None), ("answer", 2), ("yield", 4), ("prompt", 5),
    ("advance", 6), ("time_check", 7), ("answer", 8), ("advance", 9),
    ("answer", 11), ("interrupt", 12), ("closing", 13),
)
_SILENT_ACTIONS = {"yield", "interrupt"}
_NS = 1_000_000_000
_NS_PER_MS = 1_000_000
_PUNCT = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】《》<>…—–-]+")


class _InvalidEvidence(ValueError):
    pass


def _require(condition, detail):
    if not condition:
        raise _InvalidEvidence(detail)


def _object(value, name):
    _require(isinstance(value, dict), f"{name} must be an object")
    return value


def _rows(value, name):
    _require(isinstance(value, list), f"{name} must be an array")
    for index, row in enumerate(value):
        yield _object(row, f"{name}[{index}]"), f"{name}[{index}]"


def _text(value, name):
    _require(isinstance(value, str) and value.strip(), f"{name} must be nonempty text")
    return value


def _int(value, name, low=0, high=(1 << 63) - 1):
    _require(type(value) is int and low <= value <= high,
             f"{name} must be an integer in [{low}, {high}]")
    return value


def _same_clock(row, name, clock_id):
    _require(row.get("clock_id") == clock_id, f"{name}.clock_id must match the run clock")


def _time(row, name, clock_id):
    _same_clock(row, name, clock_id)
    return _int(row.get("t_ns"), f"{name}.t_ns")


def _normalize(text):
    # Same NFKC, case and punctuation rules as scripts/bench_baseline.py.
    return _PUNCT.sub("", unicodedata.normalize("NFKC", text).lower())


def _edit_distance(ref, hyp):
    previous = list(range(len(hyp) + 1))
    for index, ref_char in enumerate(ref, 1):
        current = [index]
        for column, hyp_char in enumerate(hyp, 1):
            current.append(min(previous[column] + 1, current[-1] + 1,
                               previous[column - 1] + (ref_char != hyp_char)))
        previous = current
    return previous[-1]


def _read_transcripts(payload, clock_id, wav_start, capture_end):
    transcripts = {}
    groups = [[] for _ in _SEGMENTS]
    previous_time = wav_start - 1
    previous_segment = 0
    for row, name in _rows(payload.get("transcripts"), "transcripts"):
        final_id = _text(row.get("id"), f"{name}.id")
        _require(final_id not in transcripts, f"duplicate transcript id {final_id!r}")
        final_time = _time(row, name, clock_id)
        _require(previous_time < final_time <= capture_end, f"{name} is out of time order")
        segment = _int(row.get("segment_index"), f"{name}.segment_index", high=len(_SEGMENTS) - 1)
        start, end, _ = _SEGMENTS[segment]
        # The benchmark associates finals from 0.5s before to 2.5s after a segment.
        _require(segment >= previous_segment
                 and wav_start + (start - 500) * _NS_PER_MS <= final_time
                 <= wav_start + (end + 2500) * _NS_PER_MS,
                 f"{name} is outside its baseline segment in time or sequence")
        text = _normalize(_text(row.get("text"), f"{name}.text"))
        _require(text, f"{name}.text is empty after CER normalization")
        transcripts[final_id] = (final_time, segment)
        groups[segment].append(text)
        previous_time, previous_segment = final_time, segment

    _require(len(transcripts) == 15, f"expected 15 transcripts, found {len(transcripts)}")
    _require(all(groups), "CER requires transcript evidence for all 14 baseline segments")
    edits = characters = 0
    for (_, _, ref), group in zip(_SEGMENTS, groups):
        reference = _normalize(ref)
        edits += _edit_distance(reference, "".join(group))
        characters += len(reference)
    return transcripts, Fraction(edits, characters)


def _read_actions(payload, clock_id, transcripts, feed_start, capture_end):
    rows = list(_rows(payload.get("actions"), "actions"))
    _require(len(rows) == len(_ACTIONS), f"expected 11 actions, found {len(rows)}")
    actions = {}
    used_finals = set()
    previous_time = feed_start - 1
    for (row, name), (kind, segment) in zip(rows, _ACTIONS):
        action_id = _text(row.get("id"), f"{name}.id")
        _require(action_id not in actions, f"duplicate action id {action_id!r}")
        _require(row.get("kind") == kind, f"{name}.kind must be {kind!r} for the baseline scenario")
        text = _text(row.get("text"), f"{name}.text")
        dispatch = _time(row, name, clock_id)
        _require(previous_time < dispatch <= capture_end, f"{name} is out of time order")
        _require("final_id" in row, f"{name}.final_id is required")
        final_id = row["final_id"]
        start = feed_start
        if segment is None:
            _require(final_id is None, f"{name} opening starts at feed, so final_id must be null")
        else:
            _require(isinstance(final_id, str) and final_id in transcripts, f"{name} must link an ASR final")
            _require(final_id not in used_finals, f"{name} reused transcript {final_id!r}")
            start, final_segment = transcripts[final_id]
            _require(final_segment == segment and start <= dispatch,
                     f"{name} must link an earlier final from segment {segment}")
            used_finals.add(final_id)
        actions[action_id] = {"kind": kind, "text": text, "final_id": final_id,
                              "segment": segment, "start_ns": start, "dispatch_ns": dispatch}
        previous_time = dispatch
    return actions


def _read_playback(payload, clock_id, actions, capture_end):
    spoken = {key: row for key, row in actions.items() if row["kind"] not in _SILENT_ACTIONS}
    routes = {}
    for row, name in _rows(payload.get("cache_events"), "cache_events"):
        action_id = _text(row.get("action_id"), f"{name}.action_id")
        _require(action_id in spoken and action_id not in routes, f"{name} must link a unique spoken action")
        when = _time(row, name, clock_id)
        _require(spoken[action_id]["dispatch_ns"] <= when <= capture_end,
                 f"{name} is outside the action's observation window")
        key = _text(row.get("key"), f"{name}.key")
        _require(re.fullmatch(r"[0-9a-f]{20}", key), f"{name}.key must be a ClipStore key")
        outcome = row.get("outcome")
        _require(outcome in ("hit", "miss"), f"{name}.outcome must be hit or miss")
        routes[action_id] = (when, key, outcome)
    _require(routes.keys() == spoken.keys(), "every spoken action requires a cache event")

    pcm = _object(payload.get("pcm"), "pcm")
    _require(pcm.get("boundary") == "webrtc_egress_after_duck", "pcm must be captured at outgoing WebRTC after ducking")
    rate = _int(pcm.get("sample_rate_hz"), "pcm.sample_rate_hz", low=1)
    positions = {action_id: index for index, action_id in enumerate(spoken)}
    next_offset = dict.fromkeys(spoken, 0)
    first_samples = {}
    previous_time = previous_position = -1
    for row, name in _rows(pcm.get("blocks"), "pcm.blocks"):
        action_id = _text(row.get("action_id"), f"{name}.action_id")
        _require(action_id in spoken, f"{name} must link a spoken action")
        when = _time(row, name, clock_id)
        route_time, _, route = routes[action_id]
        _require(previous_time < when <= capture_end and when >= route_time
                 and positions[action_id] >= previous_position,
                 f"{name} is outside playback or reuses an earlier action or timestamp")
        source = "cache" if route == "hit" else "live_tts"
        _require(row.get("source") == source, f"{name}.source disagrees with the cache event")
        offset = _int(row.get("offset"), f"{name}.offset")
        _require(offset == next_offset[action_id], f"{name} must start at the next contiguous PCM offset")
        samples = row.get("samples")
        _require(isinstance(samples, list) and samples and all(
            type(sample) is int and -32768 <= sample <= 32767 for sample in samples
        ), f"{name}.samples must contain signed PCM16 samples")
        if action_id not in first_samples:
            index = next((i for i, sample in enumerate(samples) if sample != 0), None)
            if index is not None:
                first_samples[action_id] = (when, index, offset, samples[index])
        next_offset[action_id] += len(samples)
        previous_time, previous_position = when, positions[action_id]
    _require(first_samples.keys() == spoken.keys(), "every spoken action requires an observed nonzero PCM sample")

    lines = []
    latency = []
    opening = None
    previous_onset = -1
    for action_id, action in spoken.items():
        block_ns, index, offset, value = first_samples[action_id]
        onset = Fraction(block_ns) + Fraction(index * _NS, rate)
        _require(previous_onset < onset <= capture_end,
                 f"{action_id!r} first PCM sample is outside the ordered run")
        elapsed = (onset - action["start_ns"]) / _NS
        previous_onset = onset
        if action["kind"] == "opening":
            opening = elapsed
        else:
            latency.append(elapsed)
        _, key, route = routes[action_id]
        lines.append({"action_id": action_id, **action, "cache_key": key,
                      "cache_outcome": route, "first_block_ns": block_ns,
                      "first_sample_in_block": index, "first_sample_offset": offset + index,
                      "first_sample_value": value, "latency_s": float(elapsed)})
    return lines, opening, latency


def _read_server_log(payload, clock_id, feed_start, wav_start, capture_end):
    log = _object(payload.get("server_log"), "server_log")
    _same_clock(log, "server_log", clock_id)
    start = _int(log.get("start_ns"), "server_log.start_ns")
    end = _int(log.get("end_ns"), "server_log.end_ns")
    established = _int(log.get("session_established_ns"), "server_log.session_established_ns")
    _require(start <= established <= feed_start <= capture_end <= end,
             "server_log must cover session establishment through capture end")
    offer_id = _text(log.get("offer_id"), "server_log.offer_id")
    completions, stops = [], []
    errors = rejected = blocking_rejections = 0
    for row, name in _rows(log.get("events"), "server_log.events"):
        when = _int(row.get("t_ns"), f"{name}.t_ns", low=start, high=end)
        kind = row.get("kind")
        if kind == "wav_feeder_completed":
            frames = _int(row.get("frames"), f"{name}.frames")
            completions.append((when, frames))
        elif kind == "runner_stopped":
            stops.append(when)
        elif kind == "ERROR":
            errors += established <= when <= capture_end
        elif kind == "rejecting_offer":
            rejected_id = _text(row.get("offer_id"), f"{name}.offer_id")
            if when <= capture_end:
                rejected += 1
                blocking_rejections += when >= established or rejected_id == offer_id
        else:
            raise _InvalidEvidence(f"{name}.kind is not a supported server event")

    _require(len(completions) == 1, "server_log requires one WAV feeder completion event")
    complete, frames = completions[0]
    _require(wav_start < complete <= capture_end, "WAV feeder completion is outside the run")
    return {"frames": frames, "errors": errors,
            "early_stops": sum(established <= when <= complete for when in stops),
            "rejecting_offers": rejected, "blocking_rejecting_offers": blocking_rejections}


def _p90(values):
    ordered = sorted(values)
    index, remainder = divmod((len(ordered) - 1) * 9, 10)
    if remainder:
        return ordered[index] + (ordered[index + 1] - ordered[index]) * Fraction(remainder, 10)
    return ordered[index]


def validate_evidence(payload, profile, *, allow_synthetic=False):
    """Return JSON-safe checks and metrics, with measured evidence required by default."""
    result = {"profile": profile if isinstance(profile, str) else None, "run_id": None,
              "evidence_kind": None, "ok": False, "qualifies_as_measured": False,
              "status": "FAIL", "checks": [], "metrics": {}}

    def check(name, passed, measured=None, threshold=None, detail=None):
        result["checks"].append({"id": name, "status": "PASS" if passed else "FAIL",
                                 "measured": measured, "threshold": threshold, "detail": detail})

    try:
        _require(profile in ("a", "b"), "profile must be a or b")
        payload = _object(payload, "evidence")
        version = _int(payload.get("schema_version"), "schema_version")
        _require(version == SCHEMA_VERSION, f"schema_version must be {SCHEMA_VERSION}")
        result["run_id"] = _text(payload.get("run_id"), "run_id")
        kind = payload.get("evidence_kind")
        _require(kind in ("measured", "synthetic"), "evidence_kind must be measured or synthetic")
        result["evidence_kind"] = kind
        check("provenance", kind == "measured" or allow_synthetic is True, kind,
              "measured or explicitly enabled synthetic", "Synthetic results are for validator tests.")
        clock = _object(payload.get("clock"), "clock")
        _require(clock.get("kind") == "monotonic_ns", "clock.kind must be monotonic_ns")
        clock_id = _text(clock.get("id"), "clock.id")
        capture_end = _int(payload.get("capture_end_ns"), "capture_end_ns")
        feed = _object(payload.get("feed"), "feed")
        _same_clock(feed, "feed", clock_id)
        feed_start = _int(feed.get("start_ns"), "feed.start_ns")
        wav_start = _int(feed.get("wav_start_ns"), "feed.wav_start_ns", low=feed_start, high=capture_end)
        http_status = _int(feed.get("http_status"), "feed.http_status")
        server_metrics = _read_server_log(payload, clock_id, feed_start, wav_start, capture_end)
        transcripts, cer = _read_transcripts(payload, clock_id, wav_start, capture_end)
        actions = _read_actions(payload, clock_id, transcripts, feed_start, capture_end)
        lines, opening, latency = _read_playback(payload, clock_id, actions, capture_end)
    except _InvalidEvidence as exc:
        check("evidence", False, detail=str(exc))
        return result

    live_misses = [line for line in lines if line["cache_outcome"] == "miss"]
    hits = len(lines) - len(live_misses)
    expected_hits = 9 if profile == "a" else 8
    expected_misses = 9 - expected_hits
    median = statistics.median(latency)
    latency_limit = Fraction(1, 2) if profile == "a" else Fraction(16, 5)
    cer_limit = Fraction(468, 10_000)
    metrics = {"feed_status": http_status, **server_metrics, "transcript_count": len(transcripts),
               "action_count": len(actions), "spoken_count": len(lines), "asr_cer": float(cer),
               "opening_audio_s": float(opening), "final_to_audio_s": {
                   "n": len(latency), "p50": float(median), "p90": float(_p90(latency))},
               "cache_hits": hits, "cache_misses": len(live_misses),
               "per_utterance": lines, "live_misses": live_misses}
    result["metrics"] = metrics
    check("associations", True, len(lines), 9, "Unique actions, ASR finals, cache events and PCM onsets.")
    check("transcript_count", True, len(transcripts), 15)
    check("action_count", True, len(actions), 11)
    for key, limit in (("feed_status", 200), ("frames", 1665), ("errors", 0),
                       ("early_stops", 0), ("blocking_rejecting_offers", 0),
                       ("cache_hits", expected_hits), ("cache_misses", expected_misses)):
        check(key, metrics[key] == limit, metrics[key], limit)
    if profile == "b":
        designated = [line["cache_key"] for line in live_misses
                      if line["kind"] == "answer" and line["segment"] == 8 and line["text"] == KB_MISS_TEXT]
        check("kb_live_miss", designated == [KB_MISS_KEY], designated, [KB_MISS_KEY],
              f"Live TTS for the designated KB answer {KB_MISS_TEXT!r}.")
    check("asr_cer", cer <= cer_limit, metrics["asr_cer"], float(cer_limit))
    check("opening_audio_s", opening <= Fraction(1, 2), metrics["opening_audio_s"], 0.5)
    check("final_to_audio_p50_s", median <= latency_limit, float(median), float(latency_limit))
    result["ok"] = all(item["status"] == "PASS" for item in result["checks"])
    result["qualifies_as_measured"] = result["ok"] and kind == "measured"
    if result["ok"]:
        result["status"] = "PASS" if kind == "measured" else "SYNTHETIC_PASS"
    return result


def _unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _reject_nonfinite(value):
    raise ValueError(f"non-finite JSON number {value!r}")


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        _reject_nonfinite(value)
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True, choices=("a", "b"))
    parser.add_argument("--evidence", required=True, type=Path, help="path to the raw JSON evidence")
    parser.add_argument("--allow-synthetic", action="store_true", help="allow labeled validator fixtures")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.evidence.read_text(encoding="utf-8"),
                             object_pairs_hook=_unique_json_object,
                             parse_constant=_reject_nonfinite, parse_float=_json_float)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Cannot read evidence: {exc}", file=sys.stderr)
        return 2
    result = validate_evidence(payload, args.profile, allow_synthetic=args.allow_synthetic)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
