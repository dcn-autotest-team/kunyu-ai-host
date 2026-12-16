"""The presenter is 小泰. Product names, user text and saved IDs stay unchanged."""

PRESENTER_NAME = "小泰"
# Recognize the previous wake word and caption source during rolling upgrades.
LEGACY_PRESENTER_NAME = "鲲语"
PRESENTER_ALIASES = (PRESENTER_NAME, LEGACY_PRESENTER_NAME)


def caption_speaker(value: str) -> str:
    """Only normalize reserved speaker labels, never the caption itself."""
    return PRESENTER_NAME if not value or value in PRESENTER_ALIASES else value
