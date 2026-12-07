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


def mask_contacts(text: str) -> str:
    """Masque les numeros de telephone, emails et liens externes dans le chat
    pour prevenir tout contournement hors plateforme.
    """
    if not text:
        return text
    text = _EMAIL_RE.sub("•••@•••", text)
    text = _URL_RE.sub("🔗 [lien bloque]", text)

    def _mask_num(m: "re.Match") -> str:
        raw = m.group(0)
        low = raw.lower()
        digits = sum(c.isdigit() for c in raw)
        if ("fcfa" in low or "xof" in low or low.endswith("f")) and digits <= 8:
            return raw
        return "☎ ••••••" if digits >= 8 else raw

    return _DIGIT_RUN_RE.sub(_mask_num, text)
