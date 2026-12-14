"""Offline worker. Run with a separate qwen-tts environment, never the meeting runtime."""
import json
import sys

import librosa
import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel


def main():
    recipe = json.load(sys.stdin)
    torch.set_num_threads(8)
    model = Qwen3TTSModel.from_pretrained(
        sys.argv[1], device_map="cpu", local_files_only=True,
        dtype=torch.float32, attn_implementation="eager",
    )
    with torch.inference_mode():
        clips, rate = model.generate_voice_design(
            text=recipe["text"], language=recipe["language"], instruct=recipe["description"],
            max_new_tokens=256,
        )
    if not torch.isfinite(torch.as_tensor(clips[0])).all() or abs(clips[0]).max() < 0.001:
        raise ValueError("silent or invalid design sample")
    # Some generations contain several seconds of silence after the final word.
    # Preserve pauses within the sample and a short margin around quiet consonants.
    start, end = librosa.effects.trim(clips[0], top_db=36, frame_length=1024, hop_length=256)[1]
    margin = int(rate * 0.15)
    sf.write(sys.argv[2], clips[0][max(0, start-margin):end+margin], rate, subtype="PCM_16")


if __name__ == "__main__":
    main()
