"""Authorized navigation, evidence-grounded views and owner review queues."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date
from math import fsum
import os
from pathlib import Path
import unicodedata

from .book import date_ok, name, names
from .journal import stable
from .security import DENIED, PENDING, highest, protected as protected_level, rank, screen
from .wire import Invalid, require, sha


def fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _grams(s):
    return {s[i:i+3] for i in range(len(s)-2)}


class Lexicon:
    """Optional discardable trigram index, never an access decision.

    Only the trusted operator supplies paths. Validate against fresh input
    even on hits: a tampered row must not be able to hide a current warning.
    """

    def __init__(self, path):
        self.path = Path(path)

    def _entries(self, items):
        return sorted((gram, key) for key, value in items.items() for gram in _grams(value))

    def build(self, header, items):
        import sqlite3
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("CREATE TABLE metadata (header BLOB)")
            con.execute("INSERT INTO metadata VALUES (?)", (stable(header),))
            con.execute("CREATE TABLE postings (gram TEXT, item TEXT, PRIMARY KEY(gram, item))")
            con.executemany("INSERT INTO postings VALUES (?,?)", self._entries(items))

    def find(self, header, items, query):
        fallback = lambda: {k for k, s in items.items() if query in s}
        if not query or len(query) < 3 or self.path.is_symlink() or not self.path.is_file():
            return fallback()
        try:
            import sqlite3
        except ImportError:
            return fallback()
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as con:
                con.execute("PRAGMA trusted_schema=OFF")
                con.execute("BEGIN")
                if con.execute("SELECT header FROM metadata").fetchall() != [(stable(header),)]:
                    return fallback()
                if con.execute("SELECT gram,item FROM postings ORDER BY gram,item").fetchall() != self._entries(items):
                    return fallback()
                matches = con.execute("SELECT item FROM postings WHERE gram=?", (query[:3],))
                return {k for k, in matches if k in items and query in items[k]}
        except (OSError, sqlite3.Error):
            return fallback()


def attention(book, scope, anchor, asof, half_life=None):
    """Unique adoptions/mentions only; mere hits and injections are separate."""
    counters = Counter()
    used = {}
    for e in book.signals:
        data = e["data"]
        if e["scope"] != scope or data["anchor"] != anchor or e["at"][:10] > asof:
            continue
        tag = data["stage"]
        counters[tag] += 1
        if tag in ("adopted", "mentioned"):
            used.setdefault(data["interaction"], e["at"][:10])
    days = date.fromisoformat(asof)
    heat = 0.0
    if half_life is not None:
        require(type(half_life) is int and half_life > 0, "positive half life required")
        heat = fsum(2**(-(days-date.fromisoformat(d)).days/half_life) for d in used.values())
    return {"counts": dict(counters), "unique": len(used), "heat": heat}


def _lines(row):
    return 1 + sum(len((v+"x").splitlines())-1 for v in row.values() if type(v) is str)


def _trim(rows, line_limit, budget):
    # UTF-8 byte count is a conservative budget for byte-fallback tokenizers,
    # not a guarantee for every host tokenizer or surrounding protocol.
    output = []
    lines = 0
    for row in rows:
        count = _lines(row)
        if lines+count <= line_limit and len(stable(output+[row])) <= budget:
            output.append(row)
            lines += count
    return output


class Navigator:
    def __init__(self, broker):
        self.gate = broker

    def recall(self, session, scope, valid_at, *, query="", required=(), lines=8, budget=4096,
               pinned=(), protected=(), half_life=None, index=None, build=False):
        gate = self.gate
        require(name(scope) and date_ok(valid_at) and type(query) is str and len(query) <= 512,
                "invalid recall")
        require(all(type(x) in (tuple, list) and names(list(x)) for x in (required, pinned, protected)),
                "invalid focus")
        require(type(lines) is int and 1 <= lines <= 1000 and type(budget) is int and 2 <= budget <= 1048576,
                "invalid context budget")
        with gate.lock:
            if not gate._live(session, scope):
                return DENIED.copy()
            try:
                books, stamp = gate._snapshot()
                allowed = {l: b for l, b in books.items() if not gate._access(session, scope, l)}
                # Do not enumerate keys from inaccessible partitions. For
                # required keys use exactly the same dependency check as read.
                keys = {k[1] for b in allowed.values() for k in b.by_key if k[0] == scope}
                keys.update(required)
                rows, levels, words, heats = {}, {}, {}, {}
                for key in sorted(keys):
                    answer, level = gate._resolve(session, books, scope, key, valid_at)
                    status = answer["status"]
                    if status not in ("ready", "disputed"):
                        if key in required:
                            return answer
                        continue
                    row = {"anchor": key, **answer}
                    if rank(screen(row)) > rank(level):
                        return PENDING.copy()
                    rows[key], levels[key] = row, level
                    words[key] = fold(key + "\n" + row.get("value", ""))
                    heats[key] = fsum(attention(b, scope, key, valid_at, half_life)["heat"]
                                      for b in allowed.values())
                header = {"format": "literal-trigram-v1", "scope": scope, "day": valid_at,
                          "levels": sorted(allowed), "policy": gate.policy, "model": session.profile.model,
                          "embedding": None, "dimension": 0, "pool": None,
                          "view": sha(stable(rows))}
                term = fold(query)
                if index is not None and not any(map(protected_level, allowed)):
                    if build:
                        index.build(header, words)
                    hits = index.find(header, words, term)
                else:
                    hits = {k for k, value in words.items() if term in value}
                visible = hits | set(required)
                if not query:
                    visible.update(pinned)
                ordered = sorted((k for k in visible if k in rows),
                                 key=lambda k: (rows[k]["status"] != "disputed", k not in required,
                                                k not in pinned, -heats[k], k not in protected, k))
                selected = _trim([rows[k] for k in ordered], lines, budget)
                if not gate._current(stamp) or not gate._live(session, scope):
                    return PENDING.copy()
                selected_keys = {r["anchor"] for r in selected}
                if not set(required) <= selected_keys:
                    return {"status": "budget_exceeded"}
                if selected:
                    session.taint = highest(session.taint, *(levels[k] for k in selected_keys))
                return {"status": "selected", "items": selected, "truncated": len(selected) < len(ordered),
                        "bytes": len(stable(selected))}
            except (Invalid, OSError):
                return PENDING.copy()

    def reflect(self, session, scope, valid_at, anchors, *, budget=8192):
        """Compile explicit base citations; there is no view-as-source API."""
        require(name(scope) and date_ok(valid_at) and names(anchors) and anchors
                and type(budget) is int and 2 <= budget <= 1048576, "named atomic inputs required")
        # A broad recall returns extra facts and marks them delivered. Select
        # only explicit dependencies, in one generation, before changing taint.
        g = self.gate
        with g.lock:
            if not g._live(session, scope):
                return DENIED.copy()
            try:
                books, stamp = g._snapshot()
                rows, levels, warnings = [], {}, []
                for key in anchors:
                    answer, level = g._resolve(session, books, scope, key, valid_at)
                    if answer["status"] not in ("ready", "disputed"):
                        return answer
                    row = {"anchor": key, **answer}
                    if rank(screen(row)) > rank(level):
                        return PENDING.copy()
                    levels[key] = level
                    if answer["status"] == "disputed":
                        warnings.append(key)
                    else:
                        rows.append(row)
                if not g._current(stamp) or not g._live(session, scope):
                    return PENDING.copy()
                if warnings:
                    if len(stable(warnings)) > budget:
                        return {"status": "budget_exceeded"}
                    session.taint = highest(session.taint, *(levels[k] for k in warnings))
                    return {"status": "disputed", "warnings": warnings}
                if sum(map(_lines, rows)) > 1000 or len(stable(rows)) > budget:
                    return {"status": "budget_exceeded"}
                response = {"status": "compiled", "citations": rows, "digest": sha(stable(rows))}
                session.taint = highest(session.taint, *levels.values())
                return response
            except (Invalid, OSError):
                return PENDING.copy()


def _urgency(c):
    return c["status"] in ("disputed", "pending")


def review_queue(book, scope, *, quota=0, focus=None, ranking=None, alternate=None, ignored=0):
    """Owner-only. Never pass a review queue to the ordinary search client.

    Ranking data must be scoped by a trusted caller. Unsupported or conflicting
    scores cannot promote anything. No response is not an adjudication.
    """
    require(name(scope) and type(quota) is int and quota >= 0 and type(ignored) is int and ignored >= 0,
            "invalid reminder configuration")
    urgent, natural, regular = [], [], []
    ranking = ranking or {}
    for key in sorted(book.cards):
        c = book.effective(key)
        if key[0] != scope or not book.needs_review(key):
            continue
        item = {"anchor": key[1], "when": key[2], "status": c["status"], "version": book.version,
                "reviewed": sorted(x["id"] for x in book.by_key[key]), "causes": c["causes"],
                "evidence": [{"id": x["id"], "source": x["receipt"], "fragment": x["fragment"],
                              "value": x.get("value"), "direction": x["direction"]}
                             for x in sorted(book.by_key[key], key=lambda x: x["id"]) if x["id"] in c["active"]]}
        item["ticket"] = sha(stable(list(key)))[:32]
        if _urgency(c):
            urgent.append(item)
        elif key[1] == focus:
            natural.append(item)
        else:
            spec = ranking.get(item["ticket"])
            if not spec or any(spec.get(k) for k in ("weak", "dormant", "self_resolving")):
                continue
            score = [spec.get(k) for k in ("impact", "difficulty", "conflict", "activity")]
            require(all(type(x) is int and x >= 0 for x in score), "invalid review ranking")
            regular.append((-sum(score), item["ticket"], item))
    regular.sort()
    rule = [uid for _, uid, _ in regular]
    if alternate is None:
        alternate = rule
    require(type(alternate) is list and sorted(alternate) == sorted(rule), "ranking must cover eligible tickets")
    limit = max(0, quota-ignored)
    return {"urgent": urgent, "in_context": natural, "ordinary": [r for _, _, r in regular[:limit]],
            "disagreements": [k for i, k in enumerate(rule) if k != alternate[i]],
            "rule_order": rule, "alternate_order": alternate}


def review_metrics(shown, resolved, important):
    """Use independent importance labels, including never-presented tasks."""
    shown, resolved, important = map(set, (shown, resolved, important))
    return {"interruptions": len(shown), "productive": len(resolved & shown),
            "missed": sorted(important-shown), "unresolved_important": sorted(important-resolved)}
