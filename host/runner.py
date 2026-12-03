"""Meeting host runner: loopback/WAV -> realtime ASR -> host brain -> LiveTalking."""
import threading
import time

import requests

from host.audio_capture import LoopbackCapture, MicrophoneCapture, WavFeeder, list_input_devices
from host.brain import MeetingHost, SERVER
from host.sensetime_asr import RealtimeASR
from utils.logger import logger


class HostRunner:
    def __init__(self):
        self.brain = None
        self.asr = None
        self.source = None
        self.mode = None
        self.wav_path = None
        self.started_at = None
        self.error = None
        self._lock = threading.Lock()

    def start(self, sessionid, agenda=None, mode="loopback", wav_path=None, device=None):
        with self._lock:
            self._stop_internal()
            self.error = None
            if not sessionid:
                raise ValueError("sessionid is required")
            if mode == "wav" and not wav_path:
                raise ValueError("wav_path is required for wav mode")
            if not self._session_exists(sessionid):
                raise ValueError("sessionid not found; connect the web page first")

            self.brain = MeetingHost(sessionid, agenda)
            self.asr = RealtimeASR(
                on_final=self.brain.on_final,
                on_delta=self.brain.on_delta,
                on_error=self._on_asr_error,
            )
            self.asr.start()
            if not self.asr.connected:
                self.error = self.asr.error or "realtime ASR not connected"
                raise RuntimeError(self.error)

            if mode == "wav":
                self.source = WavFeeder(wav_path, self.asr.send_pcm)
                self.wav_path = wav_path
            elif mode == "mic":
                self.source = MicrophoneCapture(self._gated_frame, device=device)
            else:
                self.source = LoopbackCapture(self._gated_frame, device=device)
            self.source.start()
            if mode == "wav":
                threading.Thread(target=self._watch_wav, args=(self.source, self.asr), name="wav-watch", daemon=True).start()
            self.brain.start()
            self.mode = mode
            self.started_at = time.time()
            logger.info("[HOST] runner started mode=%s session=%s", mode, sessionid)
            return self.status()

    def _gated_frame(self, pcm):
        # While the host is speaking, feed silence to ASR so its own TTS is not
        # transcribed back into the brain (no AEC available on this machine).
        if self.brain and self.brain.is_speaking():
            self.asr.send_pcm(b"\x00\x00" * 1600)
        else:
            self.asr.send_pcm(pcm)

    def _watch_wav(self, source, asr):
        while source is self.source and not source.completed:
            if getattr(source, "error", None):
                break
            time.sleep(0.5)
        if source is self.source:
            time.sleep(2.0)
            if asr is self.asr:
                try:
                    asr.finish()
                except Exception:
                    pass

    def _session_exists(self, sessionid):
        try:
            r = requests.post(
                SERVER + "/is_speaking",
                json={"sessionid": sessionid},
                timeout=5,
            )
            data = r.json()
            return r.status_code == 200 and data.get("code") == 0
        except Exception:
            return False

    def _on_asr_error(self, message):
        self.error = message

    def stop(self):
        with self._lock:
            return self._stop_internal()

    def _stop_internal(self):
        if self.source:
            try:
                self.source.stop()
            except Exception:
                pass
        if self.asr:
            try:
                self.asr.finish()
                time.sleep(1.0)
                self.asr.close()
            except Exception:
                pass
        if self.brain:
            try:
                self.brain.stop()
            except Exception:
                logger.exception("[HOST] brain stop failed:")
        self.source = None
        self.asr = None
        self.mode = None
        self.started_at = None
        logger.info("[HOST] runner stopped")
        return self.status()

    def status(self):
        brain = self.brain.status() if self.brain else None
        return {
            "running": bool(self.asr and self.asr.connected),
            "mode": self.mode,
            "started_at": self.started_at,
            "asr_connected": bool(self.asr and self.asr.connected),
            "asr_error": getattr(self.asr, "error", None) if self.asr else None,
            "source_frames": getattr(self.source, "frames", 0) if self.source else 0,
            "source_rms": getattr(self.source, "last_rms", 0.0) if self.source else 0.0,
            "wav_completed": bool(getattr(self.source, "completed", False)) if self.source else False,
            "source_error": getattr(self.source, "error", None) if self.source else None,
            "error": self.error,
            "brain": brain,
        }


runner = HostRunner()


def devices():
    return list_input_devices()
