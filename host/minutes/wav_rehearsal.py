"""Opt-in local WAV rehearsal contract; never attach audio to an existing meeting.

Only a trusted caller for a new rehearsal may pass its already authorized local
stream. This module is not a route or recorder. It never uses the live ASR,
writes media, saves embeddings or marks a person as the task owner.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO
import re
import uuid
import wave

import numpy as np

from host.diarize import SpeakerTracker
from host.minutes.summarizer import render_minutes

RATE = 16_000
FRAME = 320
MIN_TURN = 8_000
GAP = 8_000
MAX_TURN = 192_000
MAX_AUDIO = 60 * 60 * RATE
RMS_MIN = 0.012
MIN_SPEAKER_WINDOW = RATE
PREVIEW_THRESHOLD = 0.72


@dataclass(frozen=True)
class WavModels:
    """Trusted deployment paths, never user uploads or remote model names."""

    asr_model: Path
    asr_tokens: Path
    campplus_model: Path | None = None


@dataclass(frozen=True)
class TimedTurn:
    turn_id: int
    start_sample: int
    end_sample: int
    text: str
    speaker: str | None


@dataclass(frozen=True)
class TrialMinutes:
    trial_id: str
    status: str
    turns: tuple[TimedTurn, ...] = ()

    def markdown(self) -> str | None:
        if not self.turns:
            return None
        lines = []
        for turn in self.turns:
            start_ms = turn.start_sample * 1000 // RATE
            minutes, elapsed = divmod(start_ms, 60_000)
            seconds, millis = divmod(elapsed, 1000)
            label = turn.speaker or ("未标注" if self.status == "grouped" else "")
            prefix = f"{label}：" if label else ""
            text = re.sub(r"([\\\x60*_\[\]<>|])", r"\\\1", turn.text)
            lines.append(f"- {minutes:02d}:{seconds:02d}.{millis:03d} {prefix}{text}")
        return render_minutes(
            {"title_time": datetime.now().strftime("%Y-%m-%d %H:%M")},
            [], [], {},
            sections={"conversation_lines": lines},
            meta={"turns": len(self.turns), "wav_trial_speakers": self.status},
        )


def _model_file(path: Path | None) -> str:
    if path is None or not path.is_absolute() or not path.is_file():
        raise ValueError("requires a preinstalled absolute model path")
    return str(path.resolve())


def _local_recognizer(models: WavModels):
    # File-only CPU provider. No URL, HTTP client, model fetch, or ASR failover.
    model, tokens = _model_file(models.asr_model), _model_file(models.asr_tokens)
    import sherpa_onnx
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=model, tokens=tokens, num_threads=2, use_itn=True,
        language="zh", provider="cpu",
    )


def _local_speaker_extractor(path: Path | None):
    model = _model_file(path)
    import sherpa_onnx
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=model, num_threads=2, provider="cpu",
    )
    if not config.validate():
        raise ValueError("invalid local speaker model")
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    if extractor.dim != 192:
        raise ValueError("expected a 192-dimensional CAM++ model")
    return extractor


def _frame_count(wav: wave.Wave_read) -> int:
    expected = wav.getnframes()
    if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (
            RATE, 1, 2, "NONE") or not 0 < expected <= MAX_AUDIO:
        raise ValueError("requires 16 kHz mono 16-bit PCM WAV, no more than 60 minutes")
    return expected


def validate_wav_source(source: BinaryIO) -> None:
    """Validate PCM header and referenced sample length before loading models."""
    if not hasattr(source, "read") or not hasattr(source, "seek"):
        raise ValueError("requires an open local file")
    source.seek(0)
    with wave.open(source, "rb") as wav:
        frames = _frame_count(wav)
        wav.setpos(frames - 1)
        if len(wav.readframes(1)) != 2:
            raise ValueError("truncated WAV")
    source.seek(0)


def _voiced_segments(wav: wave.Wave_read):
    """Read exact PCM sample ranges, excluding final quiet frames.

    Quiet gaps delimit a turn. A forced cut or incomplete tail still gets a
    transcript, but is not eligible for a speaker label. This is not word timing.
    """
    expected = _frame_count(wav)
    start = None
    offset = trailing = spoken = 0
    forced = False
    buffer = bytearray()
    while offset < expected:
        packet = wav.readframes(min(FRAME, expected - offset))
        if not packet or len(packet) % 2:
            raise ValueError("truncated WAV")
        frame = np.frombuffer(packet, dtype="<i2").astype(np.float32) / 32768
        voiced = float(np.sqrt(np.mean(frame * frame))) >= RMS_MIN
        length = len(frame)
        if voiced:
            if start is None:
                start = offset
            spoken += length
            trailing = 0
        elif start is not None:
            trailing += length
        elif forced:
            # Do not make a continuous forced fragment eligible again until a
            # complete quiet gap has actually separated it from the last one.
            trailing += length
            if trailing >= GAP:
                trailing = 0
                forced = False
        offset += length
        if start is None:
            continue
        buffer.extend(packet)
        if trailing >= GAP:
            if spoken >= MIN_TURN:
                yield start, offset - trailing, bytes(buffer[:-2 * trailing]), not forced
            start = None
            trailing = spoken = 0
            forced = False
            buffer.clear()
        elif len(buffer) >= 2 * MAX_TURN:
            if spoken >= MIN_TURN:
                end = offset - trailing
                cutoff = len(buffer) - 2 * trailing
                yield start, end, bytes(buffer[:cutoff]), False
            start = None
            spoken = trailing = 0
            forced = True
            buffer.clear()
    if start is not None and spoken >= MIN_TURN:
        yield start, offset - trailing, bytes(buffer[:len(buffer) - 2 * trailing]), False


def _embed(extractor, pcm: np.ndarray):
    stream = extractor.create_stream()
    stream.accept_waveform(RATE, pcm)
    stream.input_finished()
    if not extractor.is_ready(stream):
        return None
    result = np.asarray(extractor.compute(stream), dtype=np.float32)
    if result.shape != (192,) or not np.all(np.isfinite(result)):
        return None
    norm = float(np.linalg.norm(result))
    return result / norm if np.isfinite(norm) and norm > 1e-8 else None


def _stable_embedding(extractor, pcm: np.ndarray):
    # Two independent chunks must support the same voice. This can reject
    # some changes of speaker inside a turn, but isn't an overlap detector.
    if len(pcm) < 2 * MIN_SPEAKER_WINDOW:
        return None
    left = _embed(extractor, pcm[:len(pcm) // 2])
    right = _embed(extractor, pcm[len(pcm) // 2:])
    if left is None or right is None or float(np.dot(left, right)) < PREVIEW_THRESHOLD:
        return None
    return left + right


def run_wav_trial(source: BinaryIO, *, authorized: bool = False,
                  models: WavModels | None = None) -> TrialMinutes:
    """Consume an authorized, already-open local WAV for this new trial only.

    Not an API authorization check; the caller must have verified the purpose
    and source. No caller-supplied turn IDs, transcript or timestamps are
    accepted. A WAV without an explicit opt-in is not read. No connection to a
    live machine or external vendor is made by this contract.
    """
    new_id = uuid.uuid4().hex
    if authorized is not True or models is None:
        return TrialMinutes(new_id, "disabled")
    try:
        _model_file(models.asr_model)
        _model_file(models.asr_tokens)
    except (AttributeError, OSError, ValueError):
        return TrialMinutes(new_id, "asr_unavailable")
    try:
        validate_wav_source(source)
    except (wave.Error, EOFError, OSError, ValueError):
        return TrialMinutes(new_id, "invalid_wav")
    try:
        recognizer = _local_recognizer(models)
    except Exception:
        return TrialMinutes(new_id, "asr_unavailable")
    try:
        extractor = _local_speaker_extractor(models.campplus_model)
    except Exception:
        extractor = None
    # We only cluster vetted local vectors. The short history intentionally
    # avoids the optional FunASR reclustering backend, imports or downloads.
    tracker = SpeakerTracker(
        threshold=PREVIEW_THRESHOLD, max_speakers=8, max_history_chunks=1,
        auto_download=False, fallback="off",
    )
    transcribed = []
    speaker_failed = extractor is None
    try:
        with wave.open(source, "rb") as wav:
            for start, end, pcm16, eligible in _voiced_segments(wav):
                pcm = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768
                stream = recognizer.create_stream()
                stream.accept_waveform(RATE, pcm)
                recognizer.decode_stream(stream)
                text = " ".join(str(stream.result.text or "").split())
                if not text:
                    continue
                speaker_id = None
                if extractor is not None and not speaker_failed and eligible:
                    try:
                        speaker_id = tracker.assign(_stable_embedding(extractor, pcm))
                    except Exception:
                        speaker_failed = True
                transcribed.append((start, end, text, speaker_id))
    except (wave.Error, EOFError, OSError, ValueError):
        return TrialMinutes(new_id, "invalid_wav")
    except Exception:
        return TrialMinutes(new_id, "asr_failed")
    finally:
        tracker.close()

    if not transcribed:
        return TrialMinutes(new_id, "no_speech")
    # Single sightings are not enough evidence for a label. Never expose partial
    # IDs if the model failed mid-run or fewer than two groups are supported.
    counts = Counter(row[3] for row in transcribed if row[3] is not None)
    visible_ids = [sid for sid, count in counts.items() if count >= 2]
    labels = {}
    if not speaker_failed and len(visible_ids) >= 2:
        labels = {sid: f"发言人 {chr(65 + index)}" for index, sid in enumerate(visible_ids)}
    turns = tuple(TimedTurn(i, start, end, text, labels.get(sid))
                  for i, (start, end, text, sid) in enumerate(transcribed, 1))
    status = "grouped" if labels else ("speaker_unavailable" if speaker_failed else "unlabeled")
    return TrialMinutes(new_id, status, turns)
