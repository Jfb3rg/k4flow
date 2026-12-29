"""Local guard against accidental disclosure in user-supplied text."""
import re
from embit.wordlists.bip39 import WORDLIST

WORDS = frozenset(WORDLIST)
# Never derive or validate a secret. Recognize common encodings by shape only.
KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:[xyzXYZtuvUV]prv[1-9A-HJ-NP-Za-km-z]{85,115}"
    r"|[5KL][1-9A-HJ-NP-Za-km-z]{50,51})(?![A-Za-z0-9])"
    r"|-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"
    r"|(?i:private[ _-]?key|privat[ _-]?nyckel|seed[ _-]?phrase|api[ _-]?key)\s*[:=]\s*\S{12,}"
    r"|\[\s*(?:\d{1,3}\s*,\s*){63}\d{1,3}\s*\]"
)
WORDS_RUN = re.compile(r"(?=(?<![a-zA-Z])((?:[a-zA-Z]{3,8}[\s,;]+){11}[a-zA-Z]{3,8}(?![a-zA-Z])))")
WARNING = "Texten kan innehålla en privat nyckel eller återställningsord. Ta bort dem och försök igen."


def check(text, *, wallet=False):
    if not text or len(text) < 15:
        return
    if KEY.search(text) or (wallet and re.search(r"\b(?:(?:0x)?[0-9a-fA-F]{64}|[1-9A-HJ-NP-Za-km-z]{87,88})\b", text)):
        raise ValueError(WARNING)
    if len(text) >= 47:
        for match in WORDS_RUN.finditer(text):
            if all(word.lower() in WORDS for word in re.split(r"[\s,;]+", match[1])):
                raise ValueError(WARNING)
