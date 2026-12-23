"""SenseTime token-plan TTS plugin (seed-tts-2.0).

Streams PCM so the avatar can start speaking before the full sentence is
synthesized; falls back to a buffered WAV request if streaming fails.
"""
import time
from io import BytesIO

import numpy as np
import resampy
import soundfile as sf

from registry import register
from tts.base_tts import BaseTTS, State, caption_text
from utils.logger import logger
from utils.sensetime import DEFAULT_VOICE, VOICES, tts_bytes, tts_stream


@register("tts", "sensetime")
class SenseTimeTTS(BaseTTS):
    def _cfg(self, textevent):
        cfg = (textevent or {}).get("tts", {}) or {}
        voice = cfg.get("ref_file") or self.opt.REF_FILE or DEFAULT_VOICE
        if voice not in VOICES:
            # config shares ref_file with the 150 clone (e.g. zh_female_ref1);
            # sending an unknown name only earns a 400 and burns the fallback layer.
            logger.warning("[TTS] SenseTime voice %r not supported; using %s", voice, DEFAULT_VOICE)
            voice = DEFAULT_VOICE
        pitch = int(cfg.get("pitch", 0) or 0)
        speed = float(cfg.get("speed", 1.0) or 1.0)
        volume = float(cfg.get("volume", 1.0) or 1.0)
        return voice, pitch, speed, volume

    def txt_to_audio(self, msg: tuple[str, dict]):
        text, textevent = msg
        voice, pitch, speed, volume = self._cfg(textevent)
        if self._stream_pcm(text, voice, pitch, speed, volume, textevent):
            return
        self._batch_wav(text, voice, pitch, speed, volume, textevent)

    def _stream_pcm(self, text, voice, pitch, speed, volume, textevent) -> bool:
        t0 = time.time()
        first = None
        frames = 0
        r = None
        try:
            r = tts_stream(
                text, voice=voice, sample_rate=self.sample_rate,
                speed=speed, volume=volume, pitch=pitch, timeout=15,
            )
            if r.status_code != 200:
                logger.error("sensetime tts stream failed: HTTP %s %s", r.status_code, r.text[:200])
                return False
            frame_bytes = self.chunk * 2  # 20 ms s16le
            buf = bytearray()
            for chunk in r.iter_content(4096):
                if self.state != State.RUNNING:
                    break
                if not chunk:
                    continue
                if first is None:
                    first = time.time() - t0
                    logger.info("-------sensetime tts first chunk:%.4fs", first)
                buf.extend(chunk)
                while len(buf) >= frame_bytes:
                    pcm = np.frombuffer(bytes(buf[:frame_bytes]), dtype=np.int16).astype(np.float32) / 32768.0
                    del buf[:frame_bytes]
                    ep = {"status": "start", "text": caption_text(text, textevent)} if frames == 0 else {}
                    ep.update(textevent)
                    self.parent.put_audio_frame(pcm, ep)
                    frames += 1
            if self.state == State.RUNNING:
                ep = {"status": "end", "text": caption_text(text, textevent)}
                ep.update(textevent)
                if len(buf) >= 2:
                    usable = len(buf) - (len(buf) % 2)
                    pcm = np.frombuffer(bytes(buf[:usable]), dtype=np.int16).astype(np.float32) / 32768.0
                    if len(pcm) < self.chunk:
                        pcm = np.pad(pcm, (0, self.chunk - len(pcm)))
                    self.parent.put_audio_frame(pcm, ep)
                else:
                    self.parent.put_audio_frame(np.zeros(self.chunk, dtype=np.float32), ep)
                frames += 1
            logger.info("-------sensetime tts stream done:%.4fs frames=%d", time.time() - t0, frames)
            return frames > 0
        except Exception as e:
            logger.error("sensetime tts stream error: %s", e)
            return frames > 0
        finally:
            if r is not None:
                r.close()

    def _batch_wav(self, text, voice, pitch, speed, volume, textevent):
        t0 = time.time()
        try:
            audio_bytes, _ = tts_bytes(
                text, voice=voice, response_format="wav",
                sample_rate=self.sample_rate, speed=speed, volume=volume, pitch=pitch,
                timeout=15,
            )
        except Exception as e:
            logger.error("sensetime tts failed: %s", e)
            return
        logger.info("-------sensetime tts time:%.4fs", time.time() - t0)

        try:
            stream, sr = sf.read(BytesIO(audio_bytes))
        except Exception as e:
            logger.error("sensetime tts decode failed: %s", e)
            return
        stream = stream.astype(np.float32)
        if stream.ndim > 1:
            stream = stream[:, 0]
        if sr != self.sample_rate:
            stream = resampy.resample(stream, sr_orig=sr, sr_new=self.sample_rate)

        total = int(stream.shape[0])
        idx = 0
        frames = 0
        while idx < total and self.state == State.RUNNING:
            piece = stream[idx:idx + self.chunk]
            if piece.shape[0] < self.chunk:
                piece = np.pad(piece, (0, self.chunk - piece.shape[0]))
            idx += self.chunk
            is_first, is_last = frames == 0, idx >= total
            eventpoint = {}
            if is_first:
                eventpoint = {"status": "start", "text": caption_text(text, textevent)}
            elif is_last:
                eventpoint = {"status": "end", "text": caption_text(text, textevent)}
            eventpoint.update(**textevent)
            self.parent.put_audio_frame(piece, eventpoint)
            frames += 1
        if frames == 1 and self.state == State.RUNNING:
            self.parent.put_audio_frame(
                np.zeros(self.chunk, dtype=np.float32),
                {"status": "end", "text": caption_text(text, textevent), **textevent})
