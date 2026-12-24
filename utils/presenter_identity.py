"""The presenter is 小泰. Product names, user text and saved IDs stay unchanged."""

PRESENTER_NAME = "小泰"
# Recognize the previous wake word and caption source during rolling upgrades.
LEGACY_PRESENTER_NAME = "鲲语"
PRESENTER_ALIASES = (PRESENTER_NAME, LEGACY_PRESENTER_NAME)
# ASR (Qwen3-ASR / SenseVoice) often writes the legacy wake word "鲲语" as a
# homophone. host/kuntai_asr.py canonicalizes these in transcripts and
# host/brain.py admits them in HOST_NAMES/ADDRESS; keep one tuple so adding a
# variant cannot fix only half of the wake-word chain (#939).
KUNYU_WAKE_ALIASES = (
    "昆宇", "坤宇", "鲲宇", "昆语", "会雨", "慧语", "汇语", "惠宇", "慧宇",
    "困宇", "困雨", "困语", "昆雨", "坤雨", "坤语", "鲲雨",
)
# Characters/words that may immediately follow a wake word without punctuation
# (shared by host/brain.py ADDRESS and host/kuntai_asr.py transcript cleanup).
WAKE_WORD_FOLLOWERS = (
    "你", "请", "现在", "今天", "还剩", "帮", "能不能", "怎么",
    "介绍", "总结", "为什么", "目前", "麻烦",
)


def caption_speaker(value: str) -> str:
    """Only normalize reserved speaker labels, never the caption itself."""
    return PRESENTER_NAME if not value or value in PRESENTER_ALIASES else value
