"""Pure-numpy acoustic echo cancellation and voice activity detection.

This module is used by the Windows external capture app.  It deliberately
depends on numpy only: no scipy, no webrtc-audio-processing, no soundcard.
That keeps the Windows demo package installable with ``pip install numpy
soundcard websockets`` and makes the algorithms unit-testable on a headless
Linux box with synthetic audio.

Signal model
------------
``ref`` is the far-end signal (WASAPI loopback of what the meeting software /
host TTS is playing).  ``mic`` is the microphone signal, which contains the
far-end echo plus near-end speech plus noise.  The NLMS filter learns the
echo path and outputs ``error = mic - echo_estimate``, i.e. the near-end
speech.

The delay between loopback and microphone is unknown (WASAPI buffering,
playback latency, driver and physical distances).  ``DelayEstimator`` finds
it with FFT cross-correlation; ``DelayAligner`` applies it to the reference
before NLMS.  A simple double-talk detector freezes adaptation when the
microphone contains much more energy than the echo estimate after the filter
has converged, so the near-end talker is not trained away.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

EPS = 1e-10


def rms(value: np.ndarray) -> float:
    """Root mean square of a frame (empty frames are silence)."""
    data = np.asarray(value, dtype=np.float64).reshape(-1)
    if data.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(data * data) + EPS))


def dbfs(value: np.ndarray) -> float:
    """dBFS-ish level; 0 dB == full-scale float sample of 1.0."""
    return 20.0 * np.log10(max(rms(value), 1e-12))


def zero_crossing_rate(frame: np.ndarray) -> float:
    """Fraction of adjacent sample pairs whose sign changes.

    Speech (especially voiced speech) has a low rate; broadband noise and
    fricatives have a high rate, which is what the VAD uses to reject hiss.
    """
    data = np.asarray(frame, dtype=np.float32).reshape(-1)
    if data.size < 2:
        return 0.0
    # signbit treats 0 as positive; subtracting 0.0 frames won't create bogus
    # crossings because the product is exactly zero.
    changes = np.count_nonzero(data[:-1] * data[1:] < 0.0)
    return float(changes) / float(data.size - 1)


@dataclass
class VadResult:
    is_speech: bool
    rms_dbfs: float
    zcr: float
    rms: float


class EnergyZcrVad:
    """Energy + zero-crossing-rate VAD with configurable thresholds.

    ``threshold_db`` is an absolute frame level in dBFS.  A frame is speech
    when it is louder than the threshold *and* its zero-crossing rate is
    below ``zcr_max``.  Both knobs can be changed at runtime (the UI exposes
    the energy threshold; the CLI exposes both).
    """

    def __init__(self, threshold_db: float = -35.0, zcr_max: float = 0.45,
                 min_rms: float = 1e-4):
        self.threshold_db = float(threshold_db)
        self.zcr_max = float(zcr_max)
        self.min_rms = float(min_rms)
        self.last = VadResult(False, -120.0, 0.0, 0.0)

    def analyze(self, frame: np.ndarray) -> VadResult:
        data = np.asarray(frame, dtype=np.float32).reshape(-1)
        level = dbfs(data)
        zcr = zero_crossing_rate(data)
        speech = bool(level >= self.threshold_db
                      and rms(data) >= self.min_rms
                      and zcr <= self.zcr_max)
        self.last = VadResult(speech, level, zcr, rms(data))
        return self.last


class DelayEstimator:
    """Estimate the loopback -> microphone delay with FFT cross-correlation.

    ``update`` takes equally sized blocks of microphone and reference
    samples and returns the lag in samples by which the microphone trails the
    reference.  Only non-negative lags up to ``max_delay_ms`` are considered;
    anything longer is treated as no echo path and the previous lag is kept.
    """

    def __init__(self, sample_rate: int = 16000, max_delay_ms: float = 300.0,
                 history_ms: float = 1500.0, min_correlation: float = 0.10):
        self.sample_rate = int(sample_rate)
        self.max_delay = max(1, int(self.sample_rate * max_delay_ms / 1000.0))
        self.history_samples = max(self.max_delay + 1,
                                   int(self.sample_rate * history_ms / 1000.0))
        self.min_correlation = float(min_correlation)
        self.lag_samples = 0
        self.last_correlation = 0.0
        self._mic = np.zeros(0, dtype=np.float64)
        self._ref = np.zeros(0, dtype=np.float64)

    def reset(self):
        self.lag_samples = 0
        self.last_correlation = 0.0
        self._mic = np.zeros(0, dtype=np.float64)
        self._ref = np.zeros(0, dtype=np.float64)

    def update(self, mic_block: np.ndarray, ref_block: np.ndarray) -> int:
        mic = np.asarray(mic_block, dtype=np.float64).reshape(-1)
        ref = np.asarray(ref_block, dtype=np.float64).reshape(-1)
        if mic.size == 0 or ref.size == 0:
            return self.lag_samples
        self._mic = np.concatenate([self._mic, mic])[-self.history_samples:]
        self._ref = np.concatenate([self._ref, ref])[-self.history_samples:]
        if self._mic.size < self.max_delay + 32:
            return self.lag_samples
        # Echo is irrelevant when the far end is quiet; keeping the previous
        # lag avoids jumping to a random peak in noise.
        if rms(self._ref) < 1e-4 or rms(self._mic) < 1e-4:
            return self.lag_samples
        n = 1 << int(np.ceil(np.log2(self._mic.size * 2)))
        mic_spec = np.fft.rfft(self._mic, n)
        ref_spec = np.fft.rfft(self._ref, n)
        corr = np.fft.irfft(mic_spec * np.conj(ref_spec), n)
        window = corr[:min(self.max_delay + 1, corr.size)]
        if window.size == 0:
            return self.lag_samples
        energy = float(np.sqrt(np.sum(self._mic ** 2) * np.sum(self._ref ** 2)))
        if energy <= EPS:
            return self.lag_samples
        peak = int(np.argmax(np.abs(window)))
        correlation = float(window[peak]) / energy
        self.last_correlation = correlation
        if abs(correlation) >= self.min_correlation:
            self.lag_samples = peak
        return self.lag_samples


class DelayAligner:
    """Delay line that returns reference samples aligned with a mic frame."""

    def __init__(self, max_delay_samples: int, frame_samples: int):
        self._need = int(max_delay_samples) + int(frame_samples) + 1
        self._buf = np.zeros(0, dtype=np.float32)

    def reset(self):
        self._buf = np.zeros(0, dtype=np.float32)

    def push(self, ref_frame: np.ndarray):
        frame = np.asarray(ref_frame, dtype=np.float32).reshape(-1)
        self._buf = np.concatenate([self._buf, frame])[-self._need:]

    def take(self, frame_samples: int, lag_samples: int) -> np.ndarray:
        """Return samples ending ``lag_samples`` before the newest sample."""
        frame_samples = int(frame_samples)
        lag = max(0, int(lag_samples))
        available = self._buf.size
        if available == 0:
            return np.zeros(frame_samples, dtype=np.float32)
        end = available - lag
        start = end - frame_samples
        out = np.zeros(frame_samples, dtype=np.float32)
        src_start = max(0, start)
        src_end = max(0, end)
        if src_end > src_start:
            dst = src_start - start
            out[dst:dst + (src_end - src_start)] = self._buf[src_start:src_end]
        return out


class EchoCanceller:
    """Sample-wise NLMS adaptive echo canceller with double-talk protection.

    Parameters
    ----------
    sample_rate:
        Working rate of the frames (16 kHz in the capture app).
    filter_ms:
        Adaptive filter length.  The echo path usually needs 30-120 ms.
    mu:
        NLMS step size (0..1).  0.4-0.6 converges quickly and stays stable
        with the norm-normalised update used here.
    dtd_ratio:
        After the filter has converged, adaptation is frozen for a block when
        residual energy exceeds this multiple of the estimated echo energy.
        That is the signature of near-end speech (double talk).
    """

    def __init__(self, sample_rate: int = 16000, filter_ms: float = 64.0,
                 mu: float = 0.5, eps: float = 1e-6, dtd_ratio: float = 2.0):
        self.sample_rate = int(sample_rate)
        self.taps = max(8, int(self.sample_rate * float(filter_ms) / 1000.0))
        self.mu = float(mu)
        self.eps = float(eps)
        self.dtd_ratio = float(dtd_ratio)
        self.weights = np.zeros(self.taps, dtype=np.float32)
        self._x_hist = np.zeros(self.taps - 1, dtype=np.float32)
        self._pre_pow = 0.0
        self._post_pow = 0.0
        self._erle_ema = 0.0
        self._converged_frames = 0
        self.erle_db = 0.0
        self.last_double_talk = False
        self.double_talk_frames = 0

    def reset(self):
        self.weights.fill(0.0)
        self._x_hist.fill(0.0)
        self._pre_pow = 0.0
        self._post_pow = 0.0
        self._erle_ema = 0.0
        self._converged_frames = 0
        self.erle_db = 0.0
        self.last_double_talk = False
        self.double_talk_frames = 0

    def process(self, mic_frame: np.ndarray, ref_frame: np.ndarray):
        """Cancel echo in one frame.

        Returns ``(output, info)``.  Both input arrays must have the same
        length; short/mismatched frames are zero-padded to the shorter one.
        ``info`` contains diagnostic values used by the UI and tests.
        """
        mic = np.asarray(mic_frame, dtype=np.float32).reshape(-1)
        ref = np.asarray(ref_frame, dtype=np.float32).reshape(-1)
        n = min(mic.size, ref.size)
        if n == 0:
            return np.zeros(0, dtype=np.float32), self.info()
        mic = mic[:n]
        ref = ref[:n]
        # x contains taps-1 history samples followed by the current block.
        x = np.concatenate([self._x_hist, ref])
        windows = np.lib.stride_tricks.sliding_window_view(x, self.taps)[:n]
        echo_pred = np.convolve(x, self.weights.astype(np.float64),
                                mode="valid")[:n].astype(np.float32)
        mic_pow = float(np.mean(mic.astype(np.float64) ** 2) + EPS)
        echo_pow = float(np.mean(echo_pred.astype(np.float64) ** 2) + EPS)
        residual = mic - echo_pred
        residual_pow = float(np.mean(residual.astype(np.float64) ** 2) + EPS)

        # A frame is safe to adapt when the microphone mostly agrees with the
        # echo prediction.  Before convergence we must adapt, otherwise the
        # filter can never learn the echo path.
        converged = self._erle_ema >= 6.0 and self._converged_frames >= 5
        double_talk = bool(
            converged
            and mic_pow > 4.0 * self.eps
            and residual_pow > self.dtd_ratio * echo_pow
            and rms(mic) > max(0.01, 2.0 * rms(echo_pred))
        )
        self.last_double_talk = double_talk
        if double_talk:
            self.double_talk_frames += 1

        adapt = not double_talk
        weights = self.weights
        out = residual.copy() if not adapt else np.empty(n, dtype=np.float32)
        if adapt:
            norm_floor = self.eps
            for i in range(n):
                window = windows[i]
                y = float(np.dot(weights, window))
                error = float(mic[i]) - y
                out[i] = error
                norm = float(np.dot(window, window)) + norm_floor
                if norm > norm_floor:
                    weights += (self.mu * error / norm) * window
        # Keep the weights bounded against pathological input.
        peak = float(np.max(np.abs(weights))) if weights.size else 0.0
        if peak > 8.0:
            weights *= 8.0 / peak

        out_pow = float(np.mean(out.astype(np.float64) ** 2) + EPS)
        instant_erle = 10.0 * np.log10(max(mic_pow, EPS) / max(out_pow, EPS))
        # Only update the convergence/ERLE estimate for echo-only blocks;
        # double talk would otherwise make the cancellation look broken.
        if not double_talk and rms(ref) > 1e-4:
            self._pre_pow = 0.9 * self._pre_pow + 0.1 * mic_pow if self._pre_pow else mic_pow
            self._post_pow = 0.9 * self._post_pow + 0.1 * out_pow if self._post_pow else out_pow
            self._erle_ema = (0.8 * self._erle_ema + 0.2 * instant_erle
                              if self._erle_ema else instant_erle)
            if self._erle_ema >= 6.0 and instant_erle >= 3.0:
                self._converged_frames += 1
            else:
                self._converged_frames = max(0, self._converged_frames - 1)
        self.erle_db = float(10.0 * np.log10(
            max(self._pre_pow, EPS) / max(self._post_pow, EPS)
        )) if self._pre_pow and self._post_pow else float(max(0.0, self._erle_ema))

        self._x_hist = x[-(self.taps - 1):].copy() if self.taps > 1 else self._x_hist
        info = self.info()
        info.update({
            "mic_rms": rms(mic),
            "output_rms": rms(out),
            "echo_rms": rms(echo_pred),
            "erle_instant_db": float(instant_erle),
        })
        return out, info

    def info(self) -> dict:
        return {
            "erle_db": float(self.erle_db),
            "double_talk": bool(self.last_double_talk),
            "double_talk_frames": int(self.double_talk_frames),
            "taps": int(self.taps),
            "converged": bool(self._converged_frames >= 5),
        }
