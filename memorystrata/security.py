"""Local classification before publication or delivery; no external calls."""
from datetime import datetime, timezone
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
    r"|(?<![0-9])[1-9][0-9]{5}(?:19|20)[0-9]{9}[0-9x](?![0-9])"
)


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
        if PERSONAL.search(s):
            upper = "sensitive"
    return upper
