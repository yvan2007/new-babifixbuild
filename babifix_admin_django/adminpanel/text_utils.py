"""Utilitaires texte partagés (anti-désintermédiation, etc.)."""
import re

_EMAIL_RE = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")
# Suite de chiffres avec separateurs eventuels (espaces, points, tirets, slashes, underscores, +).
_DIGIT_RUN_RE = re.compile(
    r"\+?\d[\d\s.\-_,/•*]{6,}\d(?:\s*(?:fcfa|xof|f\b))?",
    re.IGNORECASE,
)
# Liens externes / raccourcisseurs / reseaux sociaux / domaines nus (anti-contournement chat).
_URL_RE = re.compile(
    r"(?:"
    r"https?://\S+"
    r"|www\.[^\s]+"
    r"|(?:wa\.me|t\.me|bit\.ly|tinyurl\.com|goo\.gl|instagram\.com|facebook\.com|fb\.com|tiktok\.com|youtube\.com|youtu\.be)/\S*"
    r"|\b[a-zA-Z0-9][a-zA-Z0-9\-]{1,62}\.(?:ci|com|net|org|fr|io|co|me|xyz|app|shop|store|site|info|biz)(?:/[^\s]*)?"
    r")",
    re.IGNORECASE,
)


_EVASION_PHRASE_RE = re.compile(
    r"\b(?:watsap|watsapp|whatsapp|wts|whs|mon\s+num(?:ero)?|appelle[-\s]*moi\s+au)\b",
    re.IGNORECASE,
)
_SPELLED_DIGITS_RE = re.compile(
    r"(?:\b(?:zero|un|deux|trois|quatre|cinq|six|sept|huit|neuf)\b[\s,.\-]*){4,}",
    re.IGNORECASE,
)


def detect_contact_evasion_hits(text: str) -> int:
    """Compte les tentatives de contournement (chiffres espaces, lettres, mentions WhatsApp)."""
    if not text:
        return 0
    hits = len(_EMAIL_RE.findall(text)) + len(_URL_RE.findall(text))
    hits += sum(1 for m in _DIGIT_RUN_RE.finditer(text) if sum(c.isdigit() for c in m.group(0)) >= 8)
    hits += len(_EVASION_PHRASE_RE.findall(text))
    hits += len(_SPELLED_DIGITS_RE.findall(text))
    return hits


def mask_contacts(text: str) -> str:
    """Masque les numeros de telephone (y compris espaces/en lettres), emails et liens externes dans le chat."""
    if not text:
        return text
    text = _EMAIL_RE.sub("•••@•••", text)
    text = _URL_RE.sub("🔗 [lien bloque]", text)
    text = _SPELLED_DIGITS_RE.sub("☎ [numero en lettres bloque] ", text)
    text = _EVASION_PHRASE_RE.sub("[contact hors plateforme bloque]", text)

    def _mask_num(m: "re.Match") -> str:
        raw = m.group(0)
        low = raw.lower()
        digits = sum(c.isdigit() for c in raw)
        if ("fcfa" in low or "xof" in low or low.endswith("f")) and digits <= 8:
            return raw
        return "☎ ••••••" if digits >= 8 else raw

    return _DIGIT_RUN_RE.sub(_mask_num, text)
