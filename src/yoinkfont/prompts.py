import re
from collections import Counter


PROMPT_ID = "diary-en-v1"
PARAGRAPH = (
    "Today Maya and I packed a quick lunch box and drove past quiet hills to "
    "hear the bright jazz band at Cozy Lake. Every joyful laugh felt extra warm, "
    "just like old times with my favorite people."
)
FOOTERS = {
    "capitals": "A B D F G H J K N O P Q R S U V W X Y Z",
    "digits_punctuation": "0 1 2 3 4 5 6 7 8 9 . , ! ? ' \"",
}
SPECIMEN = "I will remember the little things."


def expected_text(footers: list[str]) -> str:
    if len(set(footers)) != len(footers) or set(footers).difference(FOOTERS):
        raise ValueError("Choose each available footer at most once.")
    return "\n".join([PARAGRAPH, *(text for key, text in FOOTERS.items() if key in footers)])


def coverage(text: str) -> dict[str, int]:
    return dict(sorted(Counter(re.sub(r"\s", "", text)).items()))


def manifest() -> dict:
    return {
        "id": PROMPT_ID,
        "text": PARAGRAPH,
        "coverage": coverage(PARAGRAPH),
        "footers": [{"id": key, "text": line, "coverage": coverage(line)}
                    for key, line in FOOTERS.items()],
        "specimen": SPECIMEN,
    }
