"""Local classification before publication or delivery; no external calls."""
from datetime import date, datetime, timezone
import re
import unicodedata

from .wire import ORDER, require

DENIED = {"status": "denied"}
PENDING = {"status": "pending"}


def rank(level):
    require(level in ORDER, "invalid level")
    return ORDER.index(level)


def protected(level):
    return rank(level) >= rank("sensitive")


def highest(*levels):
    return max(levels, key=rank)


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


# A local shape screen, not a complete DLP or a substitute for trusted
# upstream classification. No matched bytes or source path enter errors.
SECRET = re.compile(
    r"(?i)(?:\b(?:password|passphrase|client[_ -]?secret|api[_ -]?key|access[_ -]?token|"
    r"authorization|private[_ -]?key|refresh[_ -]?token|cookie|密码|密钥)[\"']?\s*[:=]\s*[\"']?[^\s\"']+"
    r"|(?:\bbearer\s+|(?:github_pat_|gh[pousr]_|sk-|AKIA|xox[baprs]-))[A-Za-z0-9_./+=-]{8,}"
    r"|-----BEGIN [\w ]*PRIVATE KEY-----|://[^/\s:@]+:[^/\s@]+@)"
)
PERSONAL = re.compile(
    r"(?i)(?:\b(?:passport|ssn|patient[_ -]?id|medical[_ -]?record|national[_ -]?id)"
    r"|身份证|病历号|护照号|银行卡号)[\"']?\s*[:=]\s*\S+"
)
CN_ID = re.compile(
    r"(?<![A-Za-z0-9])[1-9][0-9]{5}(?:19|20)[0-9]{2}"
    r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}[0-9Xx](?![A-Za-z0-9])"
)
_CN_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_ID_CHECK = "10X98765432"


def _valid_cn_id(token):
    """Validate birth date and GB 11643-1999 (MOD 11-2) check digit."""
    try:
        date(int(token[6:10]), int(token[10:12]), int(token[12:14]))
    except ValueError:
        return False
    total = sum(int(ch) * w for ch, w in zip(token[:17], _CN_ID_WEIGHTS))
    return token[17].upper() == _CN_ID_CHECK[total % 11]


def screen(payload):
    """Check final bytes and decoded fields, not a summary chosen by a caller."""
    def strings(x):
        if type(x) is str:
            yield x
        elif type(x) is list:
            for item in x:
                yield from strings(item)
        elif type(x) is dict:
            for k, v in x.items():
                yield k
                if type(v) in (str, int, float):
                    yield f"{k}={v}"
                yield from strings(v)
    upper = "public"
    for value in strings(payload):
        s = unicodedata.normalize("NFKC", value)
        s = "".join(c for c in s if unicodedata.category(c) != "Cf")
        require(not SECRET.search(s), "intake requires redaction")
        if upper != "sensitive" and (
            PERSONAL.search(s) or any(_valid_cn_id(m.group(0)) for m in CN_ID.finditer(s))
        ):
            upper = "sensitive"
    return upper
