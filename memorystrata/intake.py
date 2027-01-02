"""Explicit local file selection. No recursive discovery or document execution."""
from __future__ import annotations

from base64 import b64encode
import os
from pathlib import Path
import stat

from .book import exact, name, names, text
from .client import Client
from .journal import parse, stable
from .operator import operate
from .security import protected, rank, screen
from .tasks import validate_report
from .wire import DEFAULT_EDITION, Invalid, require, sha
from .workspace import locked

MEDIA = {".pdf": ("application/pdf", b"%PDF-", b"%%EOF"),
         ".png": ("image/png", b"\x89PNG\r\n\x1a\n", b"IEND\xaeB\x60\x82"),
         ".jpg": ("image/jpeg", b"\xff\xd8", b"\xff\xd9"),
         ".jpeg": ("image/jpeg", b"\xff\xd8", b"\xff\xd9")}


def _selected(path, workspace, cap):
    path = Path(path)
    require(not path.is_symlink() and workspace.root not in path.resolve().parents,
            "select a regular original outside the memory workspace")
    before = path.stat()
    require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= cap, "unsupported file or size")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        require(os.path.samestat(before, os.fstat(f.fileno())), "file identity changed")
        payload = f.read(cap+1)
        require(len(payload) == before.st_size and os.fstat(f.fileno()).st_mtime_ns == before.st_mtime_ns,
                "file changed; select it again")
    return payload


def _checked(workspace, contents, media, inspection):
    mime, start, end = media
    body = contents.rstrip() if mime == "application/pdf" else contents
    require(body.startswith(start) and body.endswith(end), "inconsistent media markers")
    # Shape tests are NOT a parser or evidence of safety. An independent
    # visual comparison and safe handling of embedded data are still required.
    if mime == "application/pdf":
        require(not any(s in body for s in (b"/Encrypt", b"/JavaScript", b"/EmbeddedFile", b"/Launch")),
                "opaque or active document unsupported")
    screen(contents.decode("utf-8", errors="replace"))
    data = parse(_selected(inspection, workspace, 262144))
    exact(data, "inspected sha256 text report issued trace")
    require(data["inspected"] is True and data["sha256"] == sha(contents) and
            name(data["trace"]) and text(data["text"]) and text(data["issued"]), "check the exact original")
    report = data["report"]
    validate_report(report)
    require("rows" in report and all(row["fragment"] in data["text"].splitlines() for row in report["rows"].values()),
            "checked rows must cite the transcription")
    screen(data)
    return data


def _text_original(contents, level):
    try:
        original = contents.decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("expected a UTF-8 document") from exc
    require(text(original) and "\x00" not in original and len(original) <= 65536
            and rank(screen(original)) <= rank(level), "select a smaller, approved text source")
    return original


def _valid_targets(targets, level):
    return targets is None or (names(targets) and 1 <= len(targets) <= 16
                               and rank(screen(targets)) <= rank(level))


def batch_intake(w, scope, *, manifest, approve=None):
    """Preview bounded selected files; publish all capture receipts together."""
    require(w.active() and scope in w.config["scopes"], "inactive workspace or scope")
    level = w.config["scopes"][scope]
    require(not protected(level), "batch intake is for reviewed low-risk text only")
    raw = _selected(manifest, w, 128 * 1024)
    doc = parse(raw)
    exact(doc, "files")
    files = doc["files"]
    require(type(files) is list and 1 <= len(files) <= 32, "invalid batch size")
    selected, descriptors, originals = [], [], []
    identities, digests = set(), set()
    total = 0
    for entry in files:
        exact(entry, "id path", "edition targets context")
        uid, edition, location = entry["id"], entry.get("edition", DEFAULT_EDITION), entry["path"]
        targets, context = entry.get("targets"), entry.get("context")
        require(name(uid) and name(edition) and (uid, edition) not in identities and text(location)
                and (context is None or name(context)) and _valid_targets(targets, level),
                "invalid or repeated selected source")
        path = Path(location)
        require(path.is_absolute() and path.suffix.lower() in (".md", ".txt"), "select an absolute text file")
        content = _selected(path, w, 262144)
        total += len(content)
        digest = sha(content)
        require(total <= 1024 * 1024 and digest not in digests, "batch exceeds budget or repeats source bytes")
        original = _text_original(content, level)
        identities.add((uid, edition))
        digests.add(digest)
        normalized = sorted(targets) if targets is not None else None
        descriptors.append({"id": uid, "edition": edition, "context": context, "targets": normalized,
                            "bytes": len(content), "sha256": digest})
        originals.append((path, content))
        selected.append({"external_id": uid, "edition": edition, "content": original,
                         "context": context, "targets": normalized})
    plan = {"workspace": w.identity, "scope": scope, "level": level, "policy": w.policy,
            "manifest_sha256": sha(raw), "files": descriptors}
    ticket = sha(stable(plan))
    if approve is None:
        return {"status": "preview", **plan, "approve": ticket}
    require(ticket == approve, "the reviewed files, ordering or destination changed")
    c = Client(w, scope)
    try:
        with locked(w.lockfile):
            require(w.active() and _selected(manifest, w, 128 * 1024) == raw
                    and all(_selected(path, w, 262144) == content for path, content in originals),
                    "a source or workspace changed after preview")
            return c.gate.collect_selected(c.session, scope, level, selected)
    finally:
        c.close()


def intake(w, scope, *, path, external, edition=DEFAULT_EDITION, level=None, inspection=None, context=None,
           targets=None, approve=None):
    require(w.active() and scope in w.config["scopes"] and name(external) and name(edition)
            and (context is None or name(context)), "check scope and source identity")
    path = Path(path)
    media = MEDIA.get(path.suffix.lower())
    level = level or w.config["scopes"][scope]
    require(level in w.paths and rank(level) >= rank(w.config["scopes"][scope]), "unavailable partition")
    if media:
        require(protected(level) and w.config["admitted"], "inspected media needs a protected workspace")
        require(context is None and targets is None, "inspected media uses only its checked fields")
        contents = _selected(path, w, 8*1024*1024)
        if inspection is None:
            return {"status": "inspection_required", "sha256": sha(contents), "bytes": len(contents)}
        details = _checked(w, contents, media, inspection)
        identity = "file-"+sha(stable([scope, external, edition]))[:52]
    else:
        require(path.suffix.lower() in (".txt", ".md") and inspection is None and
                level == w.config["scopes"][scope] and not protected(level),
                "text import requires a regular low-risk .md or .txt source")
        require(_valid_targets(targets, level), "select up to 16 unique reviewed fields")
        contents = _selected(path, w, 262144)
        original = _text_original(contents, level)
        details = None
    plan = {"workspace": w.identity, "scope": scope, "level": level, "policy": w.policy,
            "id": external, "edition": edition, "context": context, "bytes": len(contents),
            "sha256": sha(contents), "media": media[0] if media else "text/plain",
            "inspection": sha(stable(details)) if details else None}
    if targets is not None:
        plan["targets"] = sorted(targets)
    ticket = sha(stable(plan))
    if approve is None:
        return {"status": "preview", **plan, "approve": ticket}
    require(ticket == approve, "the reviewed original or destination changed")
    if not media:
        c = Client(w, scope)
        try:
            with locked(w.lockfile):
                # Matching an old preview is not enough if policy or the
                # owner-only file selection changed before taking the lock.
                require(w.active() and _selected(path, w, 262144) == contents,
                        "source or workspace changed after preview")
                answer = c.gate.collect(c.session, scope, external, original, edition=edition,
                                        context=context, targets=plan.get("targets"))
                if answer["status"] == "unavailable":
                    raise Invalid("storage unavailable; outcome unknown")
                require(answer["status"] == "received", "source identity reused or intake refused")
                return answer
        finally:
            c.close()
    report = details["report"]
    capture = {"origin": "inspected", "edition": edition, "text": details["text"],
               "media": media[0], "attachment": {"sha256": sha(contents), "bytes": b64encode(contents).decode()},
               "issued": details["issued"], "trace": details["trace"], "report": report,
               "authority": True, "targets": sorted(report["rows"])}
    claims = [{"id": "m-"+sha(stable([identity, key]))[:52], "anchor": key,
               "value": row["value"], "fragment": row["fragment"], "when": report["sampled"],
               "grade": "direct"} for key, row in sorted(report["rows"].items())]
    assessment = {"receipt": identity, "outcome": "ok", "claims": claims}
    current = operate(w, scope, {"action": "status", "level": level})
    operate(w, scope, {"action": "submit", "level": level, "expected": current["version"], "events": [
        {"id": identity, "op": "capture", "data": capture},
        {"id": "extract-"+identity[5:], "op": "assess", "data": assessment},
    ]})
    return {"status": "assessed", "receipt": identity, "claims": [c["id"] for c in claims]}
