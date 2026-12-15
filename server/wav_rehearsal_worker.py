"""Private subprocess for one opt-in WAV trial. No HTTP, model downloads or live paths."""
import io
import json
import os
from pathlib import Path
import sys

MAX_BYTES = 10_000_000
MAX_CONFIG_BYTES = 8_192
MAX_REPLY_BYTES = 1_048_576


def _configure_process():
    if sys.platform == "linux":
        import ctypes
        import resource
        import signal

        # Fail closed if the service already exited. A Linux child that loses
        # its parent exits even if native inference has stalled.
        parent_pid = int(os.environ["KUNYU_WAV_TRIAL_PARENT_PID"])
        libc = ctypes.CDLL(None, use_errno=True)
        if os.getppid() != parent_pid or libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            raise RuntimeError("could not establish worker ownership")
        if os.getppid() != parent_pid:
            raise RuntimeError("worker parent exited during startup")
        # Native libraries can allocate outside Python. Keep a per-job ceiling
        # in addition to the parent's wall-clock deadline and one-worker limit.
        for limit, soft, hard in (
            (resource.RLIMIT_AS, 3 * 1024 ** 3, 3 * 1024 ** 3),
            (resource.RLIMIT_CPU, 80, 85),
        ):
            _, existing_hard = resource.getrlimit(limit)
            if existing_hard != resource.RLIM_INFINITY:
                hard = min(hard, existing_hard)
            resource.setrlimit(limit, (min(soft, hard), hard))
    # Reject Python-level network and subprocess work in this one-purpose
    # child. The chosen native CPU providers also only use local model files.
    def block_external_io(event, _args):
        if (event.startswith("socket.") or event in {
                "subprocess.Popen", "os.system", "os.posix_spawn", "os.fork",
        }):
            raise RuntimeError("offline WAV trial does not permit network or subprocesses")

    sys.addaudithook(block_external_io)


def _reply(report):
    return {
        "status": report.status,
        "markdown": report.markdown(),
        "total": len(report.turns),
        "labeled": sum(turn.speaker is not None for turn in report.turns),
    }


def process_request(input_stream):
    header = input_stream.readline(MAX_CONFIG_BYTES + 1)
    if not header.endswith(b"\n") or len(header) > MAX_CONFIG_BYTES:
        raise ValueError("invalid private WAV trial framing")
    blob = input_stream.read(MAX_BYTES + 1)
    if not 0 < len(blob) <= MAX_BYTES:
        raise ValueError("invalid private WAV trial size")
    info = json.loads(header)
    from host.minutes.wav_rehearsal import WavModels, run_wav_trial
    models = WavModels(Path(info["asr_model"]), Path(info["asr_tokens"]),
                       Path(info["campplus_model"]))
    return _reply(run_wav_trial(io.BytesIO(blob), models=models, authorized=True))


def main():
    _configure_process()
    # Native log writes must not corrupt the bounded reply pipe.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as output:
        with open(os.devnull, "wb") as devnull:
            os.dup2(devnull.fileno(), sys.stdout.fileno())
        try:
            payload = json.dumps(process_request(sys.stdin.buffer),
                                 ensure_ascii=False).encode("utf-8")
        except Exception:
            return 1
        if len(payload) > MAX_REPLY_BYTES:
            return 1
        output.write(len(payload).to_bytes(4, "big"))
        output.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
