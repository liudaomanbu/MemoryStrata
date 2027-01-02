"""Authorized navigation, evidence-grounded views and owner review queues."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from math import fsum
import os
import re
from pathlib import Path
import unicodedata
from typing import Protocol

from .book import name, names
from .ledger import effective_time
from .journal import stable
from .security import DENIED, PENDING, highest, protected as protected_level, rank, screen
from .wire import Invalid, require, sha


def fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


# Lexical clues, not inferred synonyms, classifications or source evidence.
_CHUNKS = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f]+|[a-z0-9]+")
_FILLER = set("什么 哪个 哪些 如何 是否 怎么 哪里 时候 可以 the and for are was this that where when how what".split())

_MODAL = set(("能否 允许 许可 需要 必须 应该 可能 支持 禁止 不许 不能 同意 可否 "
              "can may might could would should allow allowed permitted must need required").split())
# Strip Chinese question scaffolding *before* forming topic pairs: otherwise
# a phrase like 是否允许 invents a cross-word 否允, mistaken for a subject.
_HAN_SCAFFOLD = re.compile("|".join(sorted(t for t in _MODAL | _FILLER if not t.isascii())))


def _pieces(text):
    for match in _CHUNKS.finditer(text):
        word = match.group()
        if word.isascii():
            if len(word) >= 3 and word not in _FILLER:
                yield word
        else:
            for i in range(len(word)-1):
                pair = word[i:i+2]
                if pair not in _FILLER:
                    yield pair


def _question(words, query, terms):
    """Rank explicit text before overlap. Never examine raw or candidate text."""
    exact = query.strip()
    wanted = set(_pieces(exact))
    topics = set(_pieces(_HAN_SCAFFOLD.sub(" ", exact))) - _MODAL
    aliases = {fold(t.strip()) for t in terms}
    scores = {}
    for key, value in words.items():
        if exact in value:
            scores[key] = (0, 0, "literal")
            continue
        count = sum(term in value for term in aliases)
        if count:
            scores[key] = (1, -count, "term")
            continue
        if not wanted:
            continue
        overlap = wanted.intersection(_pieces(value))
        if overlap and (not topics or not topics.isdisjoint(overlap)):
            scores[key] = (2, -len(overlap), "overlap")
    return scores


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


SEMANTIC_TOKENIZER = "nfkc-casefold-han2-ascii"


@dataclass(frozen=True)
class SemanticHeader:
    """Identity of one local, disposable view, never proof of authority."""
    source_version: str
    partition: tuple[str, str]  # (scope, delivery level)
    model: str                  # pinned embedding model/revision, not the caller's model
    dims: int
    pooling: str
    view: str                   # effective day, policy, authorized membership and text
    tokenizer: str = SEMANTIC_TOKENIZER


class SemanticView(Protocol):
    header: SemanticHeader

    def search(self, query: str, eligible: frozenset[str]) -> list[str]:
        """Return relevant IDs in descending relevance; no minimum number of hits."""
        ...


class LocalSemanticBackend(Protocol):
    def open(self, partition: tuple[str, str]) -> SemanticView:
        """Open an immutable local snapshot. No service, paths or text from the client."""
        ...


@dataclass(frozen=True)
class SemanticIndex:
    backend: LocalSemanticBackend
    model: str
    dims: int
    pooling: str

    def __post_init__(self):
        require(isinstance(self.model, str) and self.model.strip() and type(self.dims) is int
                and self.dims > 0 and isinstance(self.pooling, str) and self.pooling.strip(),
                "explicit semantic model, dimensions and pooling required")

    def header(self, source_version, partition, day, policy, words):
        return SemanticHeader(source_version, partition, self.model, self.dims, self.pooling,
                              sha(stable([day, policy, words])))

    def find(self, expected, query, eligible):
        # An unavailable optional adapter must not hide required records, emit
        # backend diagnostics, or supply a document/body in place of a verified ID.
        try:
            view = self.backend.open(expected.partition)
            def matches(header):
                return (type(header) is SemanticHeader and type(header.dims) is int
                        and header.dims > 0 and expected == header)
            if not matches(view.header):
                return []
            result = view.search(query, eligible)
            if (not matches(view.header) or type(result) not in (list, tuple)
                    or any(type(k) is not str or k not in eligible for k in result)):
                return []
            return list(dict.fromkeys(result))
        except Exception:
            # Plugin boundary only. Do not affect errors in broker/read gates.
            return []


def _rrf(lexical, semantic):
    ranks = Counter()
    for ballot in [lexical, *semantic]:
        for n, key in enumerate(ballot, start=1):
            ranks[key] += 1 / (60 + n)
    return ranks


def _relevant_hint(query, terms, key, value):
    # Stricter than ordinary word overlap: exact anchor, or complete topical
    # coverage by the question/one explicit alias. Never suggest on modal words alone.
    haystack = fold(key + "\n" + value)
    pieces = set(_pieces(haystack))
    for phrase in [query, *terms]:
        phrase = fold(phrase.strip())
        if not phrase:
            continue
        topics = set(_pieces(_HAN_SCAFFOLD.sub(" ", phrase))) - _MODAL
        if phrase == fold(key) or (topics and (phrase in haystack or topics <= pieces)):
            return True
    return False


def _candidate_hints(allowed, scope, day, query, terms, resolved, profile, *, projection=None):
    found = {}
    if not query.strip():
        return []
    for source_level, book in allowed.items():
        for key in book.cards:
            domain, anchor, when = key
            routed = resolved.get(anchor)
            if (domain != scope or not routed or book.effective(key)["status"] != "candidate"
                    or (when != "unknown" and (when > day or when < routed[1]))):
                continue
            for c in book.unreviewed(key):
                rid = c["receipt"]
                if ((projection is not None and not projection.permits(source_level, {rid}))
                        or book.owner_only_source(rid) or c["direction"] != "for" or c["kind"] == "stop"
                        or (c.get("until") and day >= c["until"])
                        or (c["kind"] == "event" and when != day)
                        or (not profile.raw_access and book.raw[rid]["origin"] != profile.actor)):
                    continue
                value = c["value"]
                if not _relevant_hint(query, terms, anchor, value):
                    continue
                # Do not clip qualifications or expose original text. A long
                # proposal is omitted as a whole when it cannot fit the budget.
                span = when + ((" 至 " + c["until"]) if c.get("until") else "")
                summary = f"{anchor}（{span}）：{value}"
                row = {"intake_id": rid, "summary": summary}
                level = routed[0]
                if len(stable(row)) <= 512 and rank(screen(row)) <= rank(level):
                    found[(rid, summary)] = row, level
    return [found[k] for k in sorted(found)]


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
    days = date.fromisoformat(asof[:10])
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
    lines, used = 0, 2  # canonical JSON array brackets
    for row in rows:
        count = _lines(row)
        if lines+count > line_limit:
            continue
        # stable(list) joins individually canonicalized rows with a single
        # ASCII comma. Measure each prospective row once, not every prefix.
        extra = len(stable(row)) + bool(output)
        if used+extra <= budget:
            output.append(row)
            lines += count
            used += extra
    return output


class Navigator:
    def __init__(self, broker, *, semantic=None):
        self.gate = broker
        self.semantic = semantic

    def recall(self, session, scope, valid_at, *, query="", required=(), lines=8, budget=4096,
               pinned=(), protected=(), half_life=None, index=None, build=False,
               mode="literal", terms=(), include_hints=False, _startup_view=None):
        gate = self.gate
        require(name(scope) and effective_time(valid_at) and type(query) is str and len(query) <= 512,
                "invalid recall")
        require(type(include_hints) is bool, "invalid hints flag")
        require(mode in ("literal", "question") and type(terms) in (tuple, list)
                and len(terms) <= 8 and all(type(t) is str and t.strip() and len(t) <= 64 for t in terms)
                and (bool(query.strip()) if mode == "question" else not terms), "invalid question or terms")
        require(all(type(x) in (tuple, list) and names(list(x)) for x in (required, pinned, protected)),
                "invalid focus")
        require(type(lines) is int and 1 <= lines <= 1000 and type(budget) is int and 2 <= budget <= 1048576,
                "invalid context budget")
        with gate.lock:
            if not gate._live(session, scope):
                return DENIED.copy()
            try:
                if _startup_view is None:
                    books, stamp = gate._snapshot()
                else:
                    books, stamp, proof = _startup_view
                    # Cache membership only selects a verification path. A
                    # small ordinary workspace can use its normal snapshot
                    # read without extra Git subprocesses. Compare both the
                    # publication and the physical bytes to the task scan.
                    if stamp.keys() == gate._verified.keys():
                        observed = {}
                        books, current = gate._snapshot(proof=observed)
                        if current != stamp or observed != proof:
                            return PENDING.copy()
                    elif not gate._revalidate_request(stamp, proof):
                        return PENDING.copy()
                    if not gate._live(session, scope):
                        return PENDING.copy()
                allowed = {l: b for l, b in books.items() if not gate._access(session, scope, l)}
                projection = gate._source_projection(session, books, scope)
                if gate._security_policy is not None and not projection.permits(gate.defaults[scope], set()):
                    return DENIED.copy()
                consulted, required_consulted = {}, {}
                # Do not enumerate keys from inaccessible partitions. For
                # required keys use exactly the same dependency check as read.
                keys = {k[1] for b in allowed.values() for k in b.by_key if k[0] == scope}
                keys.update(required)
                rows, levels, words, heats = {}, {}, {}, {}
                hint_routes = {}
                for key in sorted(keys):
                    answer, level = gate._resolve(session, books, scope, key, valid_at, projection=projection)
                    status = answer["status"]
                    roots = projection.for_anchor(gate._route(books, scope, key), key)
                    if level is not None and status in ("ready", "disputed", "absent", "pending"):
                        for part, ids in roots.items():
                            consulted.setdefault(part, set()).update(ids)
                            if key in required:
                                required_consulted.setdefault(part, set()).update(ids)
                    if include_hints and status in ("ready", "absent") and level is not None:
                        hint_routes[key] = (level, answer.get("from", ""))
                    if status == "ready" and answer.get("action_status"):
                        if key in required:
                            if rank(screen(answer)) > rank(level):
                                return PENDING.copy()
                            relevant = required_consulted if gate._security_policy is not None else consulted
                            if not gate._current(stamp) or not gate._live(session, scope) or not projection.remember(relevant):
                                return PENDING.copy()
                            session.taint = highest(session.taint, level)
                            reason = answer["action_status"]
                            return {"status": "pending", "reason": reason, "action_status": reason}
                        # Do not expose or index an older value awaiting verification.
                        continue
                    if status not in ("ready", "disputed"):
                        if key in required:
                            # Required early outcomes expose which actual
                            # prerequisite was absent or pending. Do not
                            # mark unrelated keys scanned before this one.
                            if gate._security_policy is not None and level is not None and status in ("absent", "pending"):
                                if not gate._current(stamp) or not gate._live(session, scope):
                                    return PENDING.copy()
                                if not projection.remember(required_consulted):
                                    return DENIED.copy()
                            return answer
                        continue
                    row = {"anchor": key, **answer}
                    if rank(screen(row)) > rank(level):
                        return PENDING.copy()
                    rows[key], levels[key] = row, level
                    words[key] = fold(key + "\n" + row.get("value", ""))
                    # With no decay policy every heat is neutral. Counting
                    # all signals once per key would not affect the ranking.
                    heats[key] = 0.0 if half_life is None or gate._security_policy is not None else fsum(
                        attention(b, scope, key, valid_at, half_life)["heat"] for b in allowed.values())
                term = fold(query)
                scores = {}
                fusion = {}
                if mode == "question":
                    scores = _question(words, term, terms)
                    hits = set(scores)
                    if self.semantic is not None and gate._security_policy is None:
                        ballots = []
                        try:
                            query_level = highest(session.taint, screen(query))
                        except Invalid:
                            query_level = None  # unsafe to forward; keep ordinary lexical navigation
                        for level in sorted(allowed):
                            if query_level is None or protected_level(level) or rank(query_level) > rank(level):
                                continue
                            part = {k: words[k] for k in words
                                    if levels[k] == level and rows[k]["status"] == "ready"}
                            if not part:
                                continue
                            head = self.semantic.header(stamp[level], (scope, level),
                                                        valid_at, gate.policy, part)
                            vote = self.semantic.find(head, query, frozenset(part))
                            if vote:
                                ballots.append(vote)
                        if ballots:
                            lex = sorted(scores, key=lambda k: (scores[k][:2], k not in pinned,
                                                                -heats[k], k not in protected, k))
                            fusion = _rrf(lex, ballots)
                            for key in {k for ballot in ballots for k in ballot}:
                                scores[key] = (*scores.get(key, (3, 0))[:2],
                                               "hybrid" if key in hits else "semantic")
                            hits.update(fusion)
                    for key in hits | set(required):
                        rows[key]["match"] = scores[key][2] if key in scores else "required"
                elif index is not None and gate._security_policy is None and not any(map(protected_level, allowed)):
                    header = {"format": "literal-trigram", "scope": scope, "day": valid_at,
                              "levels": sorted(allowed), "policy": gate.policy, "model": session.profile.model,
                              "embedding": None, "dimension": 0, "pool": None,
                              "view": sha(stable(rows))}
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
                                                -fusion.get(k, 0), scores.get(k, (3, 0))[:2], k not in pinned,
                                                -heats[k], k not in protected, k))
                selected = _trim([rows[k] for k in ordered], lines, budget)
                delivered = {levels[r["anchor"]] for r in selected}
                result = {"status": "selected", "items": selected, "truncated": len(selected) < len(ordered),
                          "bytes": len(stable(selected))}
                if include_hints:
                    options = _candidate_hints(allowed, scope, valid_at, query, terms, hint_routes,
                                               session.profile, projection=projection)
                    for item, _ in options:
                        for part, book in allowed.items():
                            if item["intake_id"] in book.raw:
                                consulted.setdefault(part, set()).add(item["intake_id"])
                    hints = _trim([r for r, _ in options], lines-sum(map(_lines, selected)), budget-result["bytes"])
                    shown = {(r["intake_id"], r["summary"]) for r in hints}
                    delivered.update(l for r, l in options if (r["intake_id"], r["summary"]) in shown)
                    result.update(candidate_hints=hints, candidate_hints_notice="仅供对话顺手向用户核实，不可作为已采信事实或执行依据。")
                if (not gate._current(stamp) or not gate._live(session, scope)
                        or any(gate._access(session, scope, l) for l in delivered)):
                    return PENDING.copy()
                if not projection.remember(consulted):
                    return DENIED.copy()
                if not set(required) <= {r["anchor"] for r in selected}:
                    return {"status": "budget_exceeded"}
                if delivered:
                    session.taint = highest(session.taint, *delivered)
                return result
            except (Invalid, OSError):
                return PENDING.copy()

    def reflect(self, session, scope, valid_at, anchors, *, budget=8192):
        """Compile explicit base citations; there is no view-as-source API."""
        require(name(scope) and effective_time(valid_at) and names(anchors) and anchors
                and type(budget) is int and 2 <= budget <= 1048576, "named atomic inputs required")
        # A broad recall returns extra facts and marks them delivered. Select
        # only explicit dependencies, in one generation, before changing taint.
        g = self.gate
        with g.lock:
            if not g._live(session, scope):
                return DENIED.copy()
            try:
                books, stamp = g._snapshot()
                projection = g._source_projection(session, books, scope)
                consulted = {}
                rows, levels, warnings, guarded = [], {}, [], []
                for key in anchors:
                    answer, level = g._resolve(session, books, scope, key, valid_at, projection=projection)
                    status = answer["status"]
                    if level is not None and status in ("ready", "disputed", "absent", "pending"):
                        for part, ids in projection.for_anchor(g._route(books, scope, key), key).items():
                            consulted.setdefault(part, set()).update(ids)
                    if status not in ("ready", "disputed"):
                        if g._security_policy is not None and level is not None and status in ("absent", "pending"):
                            if not g._current(stamp) or not g._live(session, scope):
                                return PENDING.copy()
                            if not projection.remember(consulted):
                                return DENIED.copy()
                        return answer
                    row = {"anchor": key, **answer}
                    if rank(screen(row)) > rank(level):
                        return PENDING.copy()
                    levels[key] = level
                    if answer["status"] == "disputed":
                        warnings.append(key)
                    elif answer.get("action_status"):
                        guarded.append(key)
                    else:
                        rows.append(row)
                if not g._current(stamp) or not g._live(session, scope):
                    return PENDING.copy()
                if not projection.remember(consulted):
                    return DENIED.copy()
                if warnings:
                    if len(stable(warnings)) > budget:
                        return {"status": "budget_exceeded"}
                    session.taint = highest(session.taint, *(levels[k] for k in warnings))
                    return {"status": "disputed", "warnings": warnings}
                if guarded:
                    session.taint = highest(session.taint, *(levels[k] for k in guarded))
                    return {"status": "pending", "reason": "verify_change"}
                if sum(map(_lines, rows)) > 1000 or len(stable(rows)) > budget:
                    return {"status": "budget_exceeded"}
                response = {"status": "compiled", "citations": rows, "digest": sha(stable(rows))}
                session.taint = highest(session.taint, *levels.values())
                return response
            except (Invalid, OSError):
                return PENDING.copy()


def _urgency(c):
    return c["status"] in ("disputed", "pending")


def _review_item(book, key, card):
    evidence = sorted(book.by_key[key], key=lambda x: x["id"])
    return {"anchor": key[1], "when": key[2], "status": card["status"], "version": book.version,
            "reviewed": [x["id"] for x in evidence], "causes": card["causes"],
            "evidence": [{"id": x["id"], "source": x["receipt"], "fragment": x["fragment"],
                          "value": x.get("value"), "direction": x["direction"]}
                         for x in evidence if x["id"] in card["active"]]}


def historical_urgent(book, scope, anchor, when):
    """Replay one owner's historical diagnostic, never a current review ticket."""
    key = (scope, anchor, when)
    if key in book.cards and book.needs_review(key):
        card = book.effective(key)
        if _urgency(card):
            return _review_item(book, key, card)
    return None


def urgent_update(before, current, scope, anchor, when):
    """Compare one owner's visible card at two verified publications."""
    key = scope, anchor, when

    def state(book):
        if book is None or key not in book.cards:
            return None, None
        card = book.effective(key)
        if not book.needs_review(key) or not _urgency(card):
            return card, None
        return card, (card["status"], tuple(card["causes"]), tuple(sorted(card["active"])))

    previous_card, old = state(before)
    current_card, new = state(current)
    if old == new:
        change = "unchanged"
    elif old is None:
        change = "opened"
    elif new is None:
        change = "closed"
    else:
        change = "updated"
    result = {"change": change, "urgent": new is not None,
              "current_status": current_card["status"] if current_card else "absent",
              "causes": list(current_card["causes"]) if current_card else []}
    if change == "closed":
        # Describe observed ledger changes, never invent a human rationale
        # or equate closure with a delivered or acknowledged notification.
        reason = "no_longer_urgent"
        if current_card:
            if current_card["review"] and current_card["review"] != previous_card["review"]:
                reason = "new_owner_review"
            elif set(current_card["active"]) != set(previous_card["active"]):
                reason = "active_evidence_changed"
        result["closure_reason"] = reason
    return result


def urgent_metadata(book, scope, after, limit):
    """Bounded owner-only discovery without constructing evidence payloads."""
    items = []
    for key in sorted(k for k in book.cards if k[0] == scope and k[1:] > after):
        card = book.effective(key)
        if not _urgency(card) or not book.needs_review(key):
            continue
        items.append({"anchor": key[1], "when": key[2], "status": card["status"],
                      "causes": list(card["causes"])})
        if len(items) > limit:
            return items[:limit], True
    return items, False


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
        item = _review_item(book, key, c)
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
