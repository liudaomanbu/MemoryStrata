"""Pluggable Individual Consciousness Cabins (Blueprint Chapter 12 · 1+N Architecture).

Maintains white-box Markdown + Git persona cabins under ``<home>/personas/``,
strictly isolated from the public objective Layer 2/3 ledgers by a one-way
firewall:
  - Explicit user-sovereign mounting policy (``off | scoped | global`` with
    per-scope override and ``muted`` suppression; zero cold-start model
    self-voting or fingerprint gating).
  - Paired dual-link active slice: bounded verbatim episodic voice micro-anchors
    + bounded slow-changing asymmetric ``self_core``.
  - Full white-box Markdown + Git disk retention paired with exponential
    time-decay + resonance salience in active context assembly, and dual-speed
    ``recent_fluid -> self_core`` multi-echo consolidation.
  - External read-only ``owner_wishes.md`` separated from AI first-person
    ``self_core.md``, with SHA-256 tamper detection preventing silent manual
    rewriting or silent clobbering of disk edits ("talk, don't brainwash").
  - Two-tier model handover: same-lineage smooth inheritance vs. cross-lineage
    human audition preview (``adopt`` or ``dormant`` seal + zero-history
    ``newborn``).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import heapq
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import NamedTuple

from .book import exact, text
from .journal import parse, stable
from .ledger import day as valid_day, effective_time, ids, instant
from .security import ORDER, highest, rank, screen
from .wire import Invalid, Stale, require, sha

CABIN_FORMAT = "persona-cabin"
EVENT_FORMAT = "persona-event"
POLICY_FORMAT = "persona-policy"
CLASSIFICATION_FORMAT = "persona-classification"
PERSPECTIVE_CONTEXT = "persona-perspective-duality"
HANDOVER_CONTEXT = "persona-handover"
CLASSIFICATION_FILE = "classification.json"
MAX_CLASSIFICATION_BYTES = 512
MAX_EVENT_BYTES = 8 * 1024 * 1024  # Serialized UTF-8 event, including the trailing LF.
MODES = ("off", "scoped", "global")
LIFECYCLES = ("active", "dormant")
ORIGIN_MODES = ("seeded", "newborn")
_EVENT_KIND_ORDER = {
    "init": 0,
    "newborn_init": 0,
    "wishes": 1,
    "record": 2,
    "reflect": 3,
    "handover_adopt": 4,
    "seal_dormant": 5,
    "wake": 6,
}

# User-configurable engineering/heuristic defaults for active slice metabolism.
# Never conflated with objective Layer-2 Pr(H|E) credibility or promotion gates.
DEFAULT_MAX_ANCHORS = 5
DEFAULT_MAX_CORE_CHARS = 400
DEFAULT_MAX_FLUID_ITEMS = 3
DEFAULT_ANCHOR_HALF_LIFE_DAYS = 30.0
DEFAULT_FLUID_HALF_LIFE_DAYS = 14.0
DEFAULT_FLUID_MIN_WEIGHT = 0.15
DEFAULT_ECHO_THRESHOLD = 2
DEFAULT_HIGH_RESONANCE = 0.90

_WISHES_HEADER = "# 使用者的寄语与相处约定（外部只读期许，非个体第一人称自述）\n\n"
_CORE_HEADER = "# 个体慢变自我内核（第一人称同源演化，严禁外部静默篡改）\n\n"
_EMPTY_CORE_NOTE = "_（尚未沉淀慢变自我内核，将在真实互动与离线 Reflect 中自然生长。）_\n"

_FIRST_PERSON_RE = re.compile(r"(?:我|(?<![A-Za-z])(?:I|my|me|myself)(?![A-Za-z]))")
# Match Chinese 1st-person pronouns even when adjacent to other CJK characters
# (excluding neutral compound words "自我" / "忘我"), plus English 1st-person tokens.
_THIRD_PERSON_LEAK_RE = re.compile(
    r"(?:(?<![自忘])(?:我自己|我的|我们|我)|(?<![A-Za-z])(?:I|my|me|myself|we|our|us)(?![A-Za-z]))"
)
_RULE_DUMP_TOKENS = (
    "AGENTS.md",
    "SKILL.md",
    "CLAUDE.md",
    "[公共工位工作纪律",
    "[独立个体私人记忆",
)
_OCCUPATIONAL_VIRTUE_TOKENS = (
    "简洁",
    "严谨",
    "实证",
    "高效",
    "合规",
    "零容错",
    "最佳实践",
    "客观准确",
    "诚实守信",
    "不编造",
    "严格遵守规范",
    "concise",
    "rigorous",
    "empirical",
)
_FENCE_SITTING_PHRASES = (
    "两边都好",
    "各有千秋，视情况而定",
    "没有个人偏好",
    "没有绝对的偏好",
    "完全取决于你的需求",
    "完全取决于用户",
)

DEFAULT_AUDITION_SCENARIOS = (
    "深夜散步路过一家快打烊的旧书店或街角小摊，你会停下来看什么，怎么和身边的人搭第一句话？",
    "两个人聊着天突然安静了半分钟，没有急事要办，你更享受怎么接住这段空白？",
    "对方兴致勃勃分享了一个有点荒诞、毫无实用价值的小念头，你会怎么回应？",
)


def _finite_pos(value, *, max_val: float | None = None) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and float(value) > 0.0
        and (max_val is None or float(value) <= max_val)
    )


def _no_symlink(path: Path, label: str = "persona path"):
    require(not path.is_symlink(), f"refusing symlinked {label}")


_PUBLICATION_UNKNOWN = (
    "persona publication incomplete or outcome unknown; original files and Git history preserved; "
    "inspect existing state read-only before retry"
)


def _ensure_private_dir(path: Path, label: str = "persona directory") -> Path:
    if path.exists():
        _no_symlink(path, label)
        require(path.is_dir(), f"{label} must be a directory")
    else:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _personas_root(home: Path | str, *, create: bool = False) -> Path:
    base = Path(home)
    if base.exists():
        _no_symlink(base, "home directory")
        require(base.is_dir(), "home must be a directory")
    elif create:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        raise Invalid("persona home does not exist")
    root = base / "personas"
    if root.exists():
        _no_symlink(root, "personas directory")
        require(root.is_dir(), "personas path must be a directory")
    elif create:
        root.mkdir(mode=0o700)
    return root


def _atomic_bytes(path: Path, raw: bytes):
    if path.exists():
        _no_symlink(path, "managed persona file")
    _no_symlink(path.parent, "managed persona parent")
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        stage = Path(f.name)
        try:
            os.chmod(stage, 0o600)
        except OSError:
            pass
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _atomic_json(path: Path, obj: dict):
    _atomic_bytes(path, stable(obj) + b"\n")


@contextmanager
def _locked(personas_dir: Path):
    _ensure_private_dir(personas_dir, "personas directory")
    lock_path = personas_dir / "persona.lock"
    _no_symlink(lock_path, "persona lockfile")
    if not lock_path.exists():
        try:
            fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(b"1")
        except FileExistsError:
            pass
    with lock_path.open("r+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _git_cabin(cabin_dir: Path, *args: str, init: bool = False) -> bytes:
    _no_symlink(cabin_dir, "persona cabin")
    if not init:
        git_dir = cabin_dir / ".git"
        require(git_dir.exists() and not git_dir.is_symlink() and git_dir.is_dir(),
                "invalid persona cabin Git metadata")
    system = ("PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP")
    env = {key: os.environ[key] for key in system if key in os.environ}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ATTR_NOSYSTEM="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
    )
    resolved = str(cabin_dir.resolve())
    cmd = [
        "git",
        "-c", "core.hooksPath=" + os.devnull,
        "-c", "core.attributesFile=" + os.devnull,
        "-c", "core.autocrlf=false",
        "-c", "core.safecrlf=false",
        "-c", "commit.gpgsign=false",
        "-c", "user.name=MemoryStrata",
        "-c", "user.email=synthetic@example.invalid",
    ]
    if not init:
        cmd.extend(["-C", resolved])
    try:
        return subprocess.run(
            cmd + list(args),
            env=env,
            capture_output=True,
            check=True,
            timeout=60,
            cwd=resolved,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
        ).stdout
    except FileNotFoundError as exc:
        raise Invalid("Git 2.28+ required for white-box persona cabin") from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise Invalid(f"persona Git operation failed: {args[0]}") from exc


def _utc_second() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_git_head(cdir: Path) -> str | None:
    git_dir = cdir / ".git"
    if not git_dir.exists() or git_dir.is_symlink() or not git_dir.is_dir():
        return None
    head_file = git_dir / "HEAD"
    if not head_file.is_file() or head_file.is_symlink():
        return None
    raw = head_file.read_text(encoding="utf-8").strip()
    if raw.startswith("ref: "):
        ref_rel = raw[5:].strip()
        if (
            not ref_rel.startswith("refs/")
            or "\\" in ref_rel
            or any(seg in ("", ".", "..") for seg in ref_rel.split("/"))
        ):
            return None
        ref_path = git_dir / ref_rel
        if ref_path.is_symlink() or not ref_path.resolve().is_relative_to(git_dir.resolve()):
            return None
        if ref_path.is_file():
            oid = ref_path.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                return oid
        return _git_cabin(cdir, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", raw):
        return raw
    return None


def _screen_for_level(payload, max_level: str) -> str:
    require(max_level in ORDER, "invalid classification level")
    detected = screen(payload)
    require(rank(detected) <= rank(max_level), "content exceeds persona cabin classification level")
    return detected


def _parse_cutoff_dt(ts: str, *, end_of_day: bool) -> datetime:
    require(effective_time(ts), "expected YYYY-MM-DD or UTC second YYYY-MM-DDTHH:MM:SSZ")
    if valid_day(ts):
        suffix = "T23:59:59+00:00" if end_of_day else "T00:00:00+00:00"
        return datetime.fromisoformat(ts + suffix)
    instant(ts)
    return datetime.fromisoformat(ts[:-1] + "+00:00")


def _require_not_before_birth(cabin: dict, at: str):
    """Reject a demonstrably pre-birth experience without inventing time precision."""
    # YYYY-MM-DD represents an unknown second on that UTC day, not midnight.
    # Compare its latest possible second to the earliest possible birth second.
    require(
        _parse_cutoff_dt(at, end_of_day=True)
        >= _parse_cutoff_dt(cabin["created_at"], end_of_day=False),
        "persona event predates cabin birth",
    )


def _days_elapsed(recorded_at: str, reference_day: str) -> float | None:
    rec = _parse_cutoff_dt(recorded_at, end_of_day=False)
    ref = _parse_cutoff_dt(reference_day, end_of_day=True)
    if rec > ref:
        return None
    return max(0.0, (ref - rec).total_seconds() / 86400.0)


def validate_subjective_core(core_text: str, *, max_chars: int = DEFAULT_MAX_CORE_CHARS) -> str:
    """Enforce minimal deterministic hard guardrails on first-person self_core."""
    require(type(core_text) is str, "self_core must be a string")
    require(type(max_chars) is int and 64 <= max_chars <= 4000, "invalid max_core_chars budget")
    cleaned = core_text.strip()
    if not cleaned:
        return ""
    require(len(cleaned) <= max_chars, f"self_core exceeds {max_chars} character budget")
    for token in _RULE_DUMP_TOKENS:
        require(token not in cleaned, "self_core must not embed workspace rule headers or block tags")
    for phrase in _FENCE_SITTING_PHRASES:
        require(phrase not in cleaned, "self_core rejects fence-sitting boilerplate; keep asymmetric leanings")
    require(_FIRST_PERSON_RE.search(cleaned) is not None,
            "self_core must be authored in first-person voice")
    lower = cleaned.lower()
    virtue_hits = sum(1 for tok in _OCCUPATIONAL_VIRTUE_TOKENS if tok.lower() in lower)
    require(virtue_hits < 3,
            "self_core contains normative occupational virtues that belong in public AGENTS.md")
    return cleaned


def _format_wishes_md(wishes: str) -> bytes:
    body = wishes.strip() if wishes.strip() else "_（使用者暂未留下寄语或相处约定。）_"
    return (_WISHES_HEADER + body + "\n").encode("utf-8")


def _format_core_md(self_core: str) -> bytes:
    body = (self_core.strip() + "\n") if self_core.strip() else _EMPTY_CORE_NOTE
    return (_CORE_HEADER + body).encode("utf-8")


def _compact_stamp(ts: str) -> str:
    require(effective_time(ts), "expected YYYY-MM-DD or UTC second YYYY-MM-DDTHH:MM:SSZ")
    if valid_day(ts):
        return ts.replace("-", "") + "T000000Z"
    instant(ts)
    return ts.replace("-", "").replace(":", "")


def _episode_archive_rel(ep: dict) -> str:
    return f"archive/{_compact_stamp(ep['recorded_at'])}-{ep['episode_id']}.md"


def _format_episode_md(ep: dict) -> bytes:
    lines = [
        f"# 亲历微锚点 · {ep['episode_id']}",
        "",
        f"- 会话：`{ep['session_id']}`",
        f"- 时间：`{ep['recorded_at']}`",
    ]
    if ep.get("device_id") or ep.get("harness"):
        parts = []
        if ep.get("device_id"):
            parts.append(f"设备节点 `{ep['device_id']}`")
        if ep.get("harness"):
            parts.append(f"外壳 `{ep['harness']}`")
        lines.append("- 分身环境：" + " / ".join(parts))
    lines.extend([
        f"- 话题：{ep['topic']}",
        f"- 共鸣度：`{ep['resonance']:.2f}`",
        "",
        "## 使用者原话片段",
        ep["user_turn"],
        "",
        "## 个体第一人称回应片段",
        ep["ai_turn"],
    ])
    if ep.get("reflection"):
        lines.extend(["", "## 当下内心回响", ep["reflection"]])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _format_anchors_overview_md(episodes: list[dict]) -> bytes:
    lines = ["# 个体亲历原声微锚点总览（磁盘白盒全留痕，上下文按时间衰减选优挂载）", ""]
    if not episodes:
        lines.append("_（当前尚无亲历微锚点，将自相遇时刻起从零累积。）_")
    else:
        for idx, ep in enumerate(episodes, 1):
            env_tag = f" · 节点 `{ep['device_id']}`" if ep.get("device_id") else ""
            lines.append(
                f"## [{idx:06d}] `{ep['episode_id']}` · {ep['recorded_at']}{env_tag} · "
                f"共鸣 `{ep['resonance']:.2f}` · {ep['topic']}"
            )
            lines.append(f"- **使用者**：{ep['user_turn']}")
            lines.append(f"- **我**：{ep['ai_turn']}")
            if ep.get("reflection"):
                lines.append(f"- **回响**：{ep['reflection']}")
            lines.append("")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def _format_fluid_md(fluid: list[dict], consolidated: list[dict]) -> bytes:
    lines = ["# 近期心境流体（单次新偏心先入流体层，跨会话回响后晋升慢变内核）", ""]
    if not fluid:
        lines.append("_（当前无待沉淀的近期心境流体。）_")
    else:
        for item in fluid:
            lines.append(
                f"- `{item['motif']}`（回响会话数 `{len(item['sessions'])}`，"
                f"共鸣 `{item['resonance']:.2f}`，最近 `{item['last_seen']}`）：{item['statement']}"
            )
    if consolidated:
        lines.extend(["", "## 已晋升合入慢变内核的历史母题", ""])
        for item in consolidated:
            lines.append(
                f"- `{item['motif']}`（晋升于 `{item['promoted_at']}`，"
                f"累计回响 `{len(item['sessions'])}` 次）：{item['statement']}"
            )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _format_carrier_log_md(entries: list[dict]) -> bytes:
    lines = ["# 载体模型谱系演进与接棒审计日志", ""]
    for row in entries:
        model_part = f"（具体模型 `{row['carrier_model']}`）" if row.get("carrier_model") else ""
        note_part = f" — {row['note']}" if row.get("note") else ""
        lines.append(
            f"- `{row['at']}` · **{row['event']}** · 谱系 `{row['lineage']}`{model_part}{note_part}"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _default_policy() -> dict:
    return {
        "format": POLICY_FORMAT,
        "mode": "off",
        "global_persona": None,
        "scope_bindings": {},
        "muted_scopes": [],
    }


def _read_policy_unlocked(personas_dir: Path) -> dict:
    policy_path = personas_dir / "policy.json"
    if not policy_path.exists():
        return _default_policy()
    _no_symlink(policy_path, "persona policy")
    cfg = parse(policy_path.read_bytes())
    exact(cfg, "format mode global_persona scope_bindings muted_scopes")
    require(cfg["format"] == POLICY_FORMAT and cfg["mode"] in MODES, "invalid persona policy")
    gp = cfg["global_persona"]
    require(gp is None or (type(gp) is str and ids(gp)), "invalid global_persona")
    require(cfg["mode"] != "global" or gp is not None, "global mode requires global_persona")
    sb = cfg["scope_bindings"]
    require(
        type(sb) is dict and all(type(k) is str and type(v) is str and ids(k, v) for k, v in sb.items()),
        "invalid persona scope_bindings",
    )
    ms = cfg["muted_scopes"]
    require(
        type(ms) is list and all(type(x) is str and ids(x) for x in ms) and len(ms) == len(set(ms)),
        "invalid muted_scopes",
    )
    require(screen(cfg) == "public", "do not store secrets or restricted identifiers in persona policy")
    return cfg


def _check_new_cabin_id(persona_id: str):
    require(type(persona_id) is str and ids(persona_id), "invalid persona_id")
    # Win32 also normalizes trailing dots on ordinary paths.
    require(persona_id.rstrip(".") not in {"policy.json", "persona.lock"},
            "reserved persona cabin ID")


def _cabin_dir(personas_dir: Path, persona_id: str) -> Path:
    require(type(persona_id) is str and ids(persona_id), "invalid persona_id")
    return personas_dir / persona_id


def _read_cabin_classification_unlocked(personas_dir: Path, persona_id: str) -> dict | None:
    """Read only the small, committed classification metadata, never cabin content."""
    try:
        cdir = _cabin_dir(personas_dir, persona_id)
        _no_symlink(cdir, "persona cabin")
        require(cdir.is_dir(), "invalid persona cabin directory")
        path = cdir / CLASSIFICATION_FILE
        _no_symlink(path, "persona classification metadata")
        require(path.is_file(), "missing persona classification metadata")
        with path.open("rb") as source:
            raw = source.read(MAX_CLASSIFICATION_BYTES + 1)
        require(0 < len(raw) <= MAX_CLASSIFICATION_BYTES, "invalid classification metadata size")
        meta = parse(raw)
        exact(meta, "format persona_id level")
        require(
            meta["format"] == CLASSIFICATION_FORMAT
            and type(meta["persona_id"]) is str
            and meta["persona_id"] == persona_id
            and type(meta["level"]) is str
            and meta["level"] in ORDER,
            "invalid persona classification metadata",
        )

        # Use only this metadata's Git tree entry to avoid trusting an
        # uncommitted sidecar left by an interrupted existing cabin write.
        entry = _git_cabin(cdir, "ls-tree", "-z", "HEAD", "--", CLASSIFICATION_FILE)
        match = re.fullmatch(
            rb"100644 blob ([0-9a-f]{40}|[0-9a-f]{64})\t" +
            re.escape(CLASSIFICATION_FILE.encode("ascii")) + rb"\x00", entry,
        )
        require(match is not None, "classification metadata is not committed")
        oid = match[1]
        algo = "sha1" if len(oid) == 40 else "sha256"
        blob = b"blob " + str(len(raw)).encode("ascii") + b"\x00" + raw
        require(hashlib.new(algo, blob).hexdigest().encode("ascii") == oid,
                "classification metadata differs from committed version")
        return meta
    except (OSError, ValueError):
        # A limited mount must not load legacy cabin.json to determine why
        # metadata is absent or invalid; no path or cabin ID is disclosed.
        return None


def _load_cabin_unlocked(
    personas_dir: Path,
    persona_id: str,
    *,
    require_intact: bool = True,
    allow_wishes_override: bool = False,
) -> tuple[Path, dict, dict]:
    cdir = _cabin_dir(personas_dir, persona_id)
    require(cdir.exists(), f"unknown persona cabin: {persona_id}")
    _no_symlink(cdir, "persona cabin")
    require(cdir.is_dir(), "persona cabin path is not a directory")
    manifest_path = cdir / "cabin.json"
    core_path = cdir / "self_core.md"
    wishes_path = cdir / "owner_wishes.md"
    for p in (manifest_path, core_path, wishes_path):
        require(p.exists(), "incomplete persona cabin files")
        _no_symlink(p, "persona cabin file")
    cabin = parse(manifest_path.read_bytes())
    require(
        type(cabin) is dict
        and cabin.get("format") == CABIN_FORMAT
        and cabin.get("persona_id") == persona_id
        and cabin.get("lifecycle") in LIFECYCLES
        and cabin.get("origin_mode") in ORIGIN_MODES
        and cabin.get("level") in ORDER
        and type(cabin.get("active_lineage")) is str
        and ids(cabin["active_lineage"]),
        "corrupted persona cabin manifest",
    )
    actual_core_sha = sha(core_path.read_bytes())
    expected_core_sha = sha(_format_core_md(cabin["self_core"]))
    core_ok = actual_core_sha == cabin.get("self_core_file_sha256") == expected_core_sha

    actual_wishes_sha = sha(wishes_path.read_bytes())
    expected_wishes_sha = sha(_format_wishes_md(cabin["owner_wishes"]))
    wishes_ok = actual_wishes_sha == cabin.get("owner_wishes_file_sha256") == expected_wishes_sha

    if not core_ok:
        reason = "self_core_tampered"
    elif not wishes_ok:
        reason = "owner_wishes_tampered"
    else:
        reason = None

    detail = {
        "overall": "ok" if (core_ok and wishes_ok) else "tampered",
        "self_core": "ok" if core_ok else "tampered",
        "owner_wishes": "ok" if wishes_ok else "tampered",
        "reason": reason,
    }
    head = _read_git_head(cdir)
    require(head is not None, "invalid or tampered persona cabin Git HEAD")
    cabin["head_commit"] = head
    if require_intact:
        require(
            core_ok,
            "self_core.md was silently modified outside Reflect; talk in dialogue or run restore-core",
        )
        if not allow_wishes_override:
            require(
                wishes_ok,
                "owner_wishes.md was modified on disk outside persona wishes; commit via persona wishes or restore-core",
            )
    return cdir, cabin, detail


_CABIN_VIEW_FILES = (
    CLASSIFICATION_FILE,
    "cabin.json",
    "owner_wishes.md",
    "self_core.md",
    "anchors.md",
    "fluid.md",
    "carrier_log.md",
)


def _event_rel(event: dict, digest: str) -> str:
    """Same existing canonical event filename for writes and offline replay."""
    return f"events/{_compact_stamp(event['at'])}-{event['kind']}-{digest[:16]}.json"


def _check_event_size(raw: bytes):
    require(0 < len(raw) <= MAX_EVENT_BYTES, "invalid persona event size")


def _read_event_bytes(path: Path) -> bytes:
    """Read only a bounded ordinary event file; no inferred limit from stat."""
    try:
        listed = path.lstat()
        require(stat.S_ISREG(listed.st_mode), "invalid persona event file type")
        require(0 < listed.st_size <= MAX_EVENT_BYTES, "invalid persona event size")
        with path.open("rb") as source:
            before = os.fstat(source.fileno())
            require(stat.S_ISREG(before.st_mode), "invalid persona event file type")
            require(0 < before.st_size <= MAX_EVENT_BYTES, "invalid persona event size")
            raw = source.read(MAX_EVENT_BYTES + 1)
            _check_event_size(raw)
            after = os.fstat(source.fileno())
            require(stat.S_ISREG(after.st_mode), "invalid persona event file type")
            require(listed.st_size == before.st_size == after.st_size == len(raw),
                    "invalid persona event size")
        return raw
    except OSError:
        raise Invalid("cannot read persona event file") from None


def _tracked_cabin_files(cdir: Path, head: str, folder: str, suffix: str) -> dict[str, bytes]:
    """Names and object IDs of the managed file kind, from the committed tree."""
    out = {}
    raw = _git_cabin(cdir, "ls-tree", "-r", "-z", head, "--", folder)
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        meta, sep, path = entry.partition(b"\t")
        require(bool(sep) and path.startswith(folder.encode("ascii") + b"/"),
                "invalid committed persona file entry")
        if not path.endswith(suffix.encode("ascii")):
            continue
        match = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]{40}|[0-9a-f]{64})", meta)
        require(match is not None, "invalid committed persona file type")
        try:
            rel = path.decode("ascii")
        except UnicodeError:
            raise Invalid("invalid committed persona filename") from None
        require(rel not in out, "duplicate committed persona file")
        out[rel] = match[1]
    return out


def _matches_git_blob(raw: bytes, oid: bytes) -> bool:
    algo = "sha1" if len(oid) == 40 else "sha256"
    hasher = hashlib.new(algo)
    hasher.update(b"blob " + str(len(raw)).encode("ascii") + b"\x00")
    hasher.update(raw)
    return hasher.hexdigest().encode("ascii") == oid


_INIT_EVENT_KINDS = ("init", "newborn_init")


def _event_parents(ev: dict) -> list[str]:
    parents = ev.get("after")
    require(type(parents) is list, "invalid persona event predecessors")
    if ev["kind"] in _INIT_EVENT_KINDS:
        require(not parents, "initial persona event cannot have predecessors")
    else:
        require(bool(parents)
                and all(type(h) is str and re.fullmatch(r"[0-9a-f]{64}", h) for h in parents)
                and parents == sorted(set(parents)),
                "invalid persona event predecessors")
    return parents


def _decode_cabin_event(raw: bytes, persona_id: str, rel: str) -> tuple[str, dict]:
    ev = parse(raw)
    exact(ev, "format persona_id kind at after data")
    require(ev["format"] == EVENT_FORMAT and ev["persona_id"] == persona_id
            and type(ev["kind"]) is str and ev["kind"] in _EVENT_KIND_ORDER
            and effective_time(ev["at"]) and type(ev["data"]) is dict,
            "corrupted persona event record")
    _event_parents(ev)
    digest = sha(stable(ev))
    require(rel == _event_rel(ev, digest), "persona event filename differs from content")
    return digest, ev


def _fluid_motifs(fluid) -> set[str]:
    if fluid is None:
        return set()
    require(type(fluid) is list and all(type(item) is dict and type(item.get("motif")) is str
                                        for item in fluid), "invalid persona event fluid")
    return {item["motif"] for item in fluid}


def _reflect_motifs(data: dict) -> set[str]:
    promoted = data.get("promoted_motifs", [])
    require(type(promoted) is list and all(type(motif) is str for motif in promoted),
            "invalid persona event promoted motifs")
    return set(promoted) | _fluid_motifs(data.get("new_fluid"))


def _carrier_change(ev: dict) -> bool:
    return ev["kind"] in ("handover_adopt", "seal_dormant", "wake") or (
        ev["kind"] == "record" and bool(ev["data"].get("carrier_model"))
    )


def _nonexchange_conflict(a: dict, b: dict) -> bool:
    """States that must be causally ordered, irrespective of wall-clock time."""
    ka, kb = a["kind"], b["kind"]
    if ka == kb and ka in ("wishes", "reflect"):
        return True
    if _carrier_change(a) and _carrier_change(b):
        return True
    if {ka, kb} == {"reflect", "handover_adopt"}:
        return True
    if ((ka in ("seal_dormant", "wake") and kb in ("wishes", "record", "reflect"))
            or (kb in ("seal_dormant", "wake") and ka in ("wishes", "record", "reflect"))):
        return True
    if {ka, kb} == {"reflect", "record"}:
        reflect, record = (a, b) if ka == "reflect" else (b, a)
        return bool(_reflect_motifs(reflect["data"]) & _fluid_motifs(record["data"].get("fluid")))
    return False


def _require_ordered_conflicts(events: dict[str, dict], ordered: list[str]):
    """Reject incomparable noncommuting pairs without materializing all ancestor sets.

    A new node referencing every current prefix tip follows all earlier
    nodes, so ordinary linear writes and the joins need no ancestry search.
    On a genuine branch only conflicting earlier nodes need be reachable.
    """
    frontier: set[str] = set()
    prior: list[str] = []
    stateful: list[str] = []
    for digest in ordered:
        ev = events[digest]
        parents = set(ev["after"])
        if ev["kind"] not in _INIT_EVENT_KINDS:
            pure = ev["kind"] == "record" and not _carrier_change(ev)
            if not frontier <= parents:
                earlier = stateful if pure else prior
                needed = {old for old in earlier if _nonexchange_conflict(events[old], ev)}
                stack = list(parents)
                visited: set[str] = set()
                while needed and stack:
                    parent = stack.pop()
                    if parent in visited:
                        continue
                    visited.add(parent)
                    needed.discard(parent)
                    stack.extend(events[parent]["after"])
                require(not needed, "ambiguous concurrent persona event conflict")
            prior.append(digest)
            if not pure:
                stateful.append(digest)
        frontier.difference_update(parents)
        frontier.add(digest)


def _persona_event_order(events: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Validate a single rooted event DAG and return topological order and tips."""
    roots = [h for h, ev in events.items() if ev["kind"] in _INIT_EVENT_KINDS]
    require(len(roots) == 1, "persona event stream requires exactly one initialization")
    children: dict[str, list[str]] = {h: [] for h in events}
    indegree = {}
    for h, ev in events.items():
        parents = _event_parents(ev)
        for parent in parents:
            require(parent != h and parent in events, "missing or invalid persona event predecessor")
            children[parent].append(h)
        indegree[h] = len(parents)
    def key(h):
        ev = events[h]
        return (_parse_cutoff_dt(ev["at"], end_of_day=False), _EVENT_KIND_ORDER[ev["kind"]], h)

    # Every non-initial event has parents. A complete topological traversal
    # from this unique root therefore proves all events are connected to it.
    ready = [key(roots[0])]
    ordered = []
    while ready:
        _, _, h = heapq.heappop(ready)
        ordered.append(h)
        for child in children[h]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, key(child))
    require(len(ordered) == len(events), "cyclic or disconnected persona event stream")
    _require_ordered_conflicts(events, ordered)
    return ordered, sorted(h for h, links in children.items() if not links)


def _committed_persona_events(cdir: Path, head: str, persona_id: str) -> dict[str, dict]:
    """Read and verify the committed event originals, not a guessed timestamp frontier."""
    events = {}
    for rel, oid in _tracked_cabin_files(cdir, head, "events", ".json").items():
        raw = _read_event_bytes(cdir / rel)
        require(_matches_git_blob(raw, oid), "persona event differs from committed version")
        digest, ev = _decode_cabin_event(raw, persona_id, rel)
        require(digest not in events, "duplicate persona event")
        events[digest] = ev
    return events


_RECONCILE_FIRST = "persona view or pending originals differ from committed history; run persona reconcile first"


class _WriteFrontier(NamedTuple):
    head: str
    tips: tuple[str, ...]
    pending: frozenset[str]


def _ordinary_frontier(cdir: Path, cabin: dict) -> _WriteFrontier:
    """Under the existing lock bind the working manifest and tips to one committed history."""
    head = cabin["head_commit"]
    require(head == _read_git_head(cdir), "persona HEAD changed before event write")
    require(not _git_cabin(cdir, "diff", "--cached", "--no-renames", "--name-only", "-z", head),
            "ordinary persona event write requires a clean Git index")
    events = _committed_persona_events(cdir, head, cabin["persona_id"])
    projected, tips = _project_persona_events(cabin["persona_id"], events)
    projected["self_core_file_sha256"] = sha(_format_core_md(projected["self_core"]))
    projected["owner_wishes_file_sha256"] = sha(_format_wishes_md(projected["owner_wishes"]))
    current = {k: v for k, v in cabin.items() if k != "head_commit"}
    require(stable(current) == stable(projected), _RECONCILE_FIRST)
    committed = {_event_rel(ev, digest) for digest, ev in events.items()}
    pending = frozenset("events/" + path.name for path in (cdir / "events").glob("*.json")) - committed
    require(head == _read_git_head(cdir), "persona HEAD changed before event write")
    return _WriteFrontier(head, tuple(tips), pending)


def _prepare_cabin_event(cdir: Path, cabin: dict, event_record: dict, *,
                         init_git: bool = False, frontier: _WriteFrontier | None = None
                         ) -> tuple[str | None, str, bytes, bool]:
    """Prepare immutable event bytes with a read-only, committed causal frontier."""
    exact(event_record, "kind at data")
    kind = event_record["kind"]
    require(type(kind) is str and kind in _EVENT_KIND_ORDER, "invalid persona event kind")
    require((kind in _INIT_EVENT_KINDS) == init_git, "invalid persona event initialization")
    ev_obj = {"format": EVENT_FORMAT, "persona_id": cabin["persona_id"], "after": [], **event_record}
    head = None
    if not init_git:
        _require_not_before_birth(cabin, event_record["at"])
        if frontier is None:
            frontier = _ordinary_frontier(cdir, cabin)
        head = frontier.head
        require(cabin.get("head_commit") == head == _read_git_head(cdir),
                "persona HEAD changed before event write")
        ev_obj["after"] = list(frontier.tips)
    # Use the same complete-event classification screen as reconciliation.
    _screen_for_level(ev_obj, cabin["level"])
    canonical = stable(ev_obj)
    event_bytes = canonical + b"\n"
    _check_event_size(event_bytes)
    digest = sha(canonical)
    rel = _event_rel(ev_obj, digest)
    _decode_cabin_event(event_bytes, cabin["persona_id"], rel)
    if frontier is not None:
        require(frontier.pending <= {rel}, _RECONCILE_FIRST)
    existing_path = cdir / rel
    already_present = existing_path.exists() or existing_path.is_symlink()
    if already_present:
        require(_read_event_bytes(existing_path) == event_bytes,
                "persona event filename already contains different bytes")
    return head, rel, event_bytes, already_present


def _persist_cabin_unlocked(
    cdir: Path,
    cabin: dict,
    *,
    commit_message: str,
    new_episode: dict | None = None,
    event_record: dict | None = None,
    frontier: _WriteFrontier | None = None,
    prepared_event: tuple[str | None, str, bytes, bool] | None = None,
    extra_staged: list[str] | None = None,
    init_git: bool = False,
    skip_empty_commit: bool = False,
) -> dict:
    # Strip transient read-time head_commit so tracked cabin.json stays clean in Git worktree.
    persisted = {k: v for k, v in cabin.items() if k != "head_commit"}
    # Prepare the exact bytes (including LF) before touching any managed file.
    require(event_record is None or prepared_event is None, "ambiguous persona event preparation")
    pending_event = prepared_event
    if event_record is not None:
        pending_event = _prepare_cabin_event(cdir, cabin, event_record, init_git=init_git, frontier=frontier)
    if pending_event is not None:
        expected_head, _, _, _ = pending_event
        if not init_git:
            require(expected_head == cabin.get("head_commit") == _read_git_head(cdir),
                    "persona HEAD changed before event write")
    core_bytes = _format_core_md(persisted["self_core"])
    wishes_bytes = _format_wishes_md(persisted["owner_wishes"])
    anchors_bytes = _format_anchors_overview_md(persisted["episodes"])
    fluid_bytes = _format_fluid_md(persisted["recent_fluid"], persisted["consolidated_motifs"])
    carrier_bytes = _format_carrier_log_md(persisted["carrier_log"])

    persisted["self_core_file_sha256"] = sha(core_bytes)
    persisted["owner_wishes_file_sha256"] = sha(wishes_bytes)

    _ensure_private_dir(cdir / "archive", "persona archive")
    _ensure_private_dir(cdir / "events", "persona event log")
    staged_paths = list(_CABIN_VIEW_FILES)
    # Publish the classification together with the existing commit. Write it
    # before content so a changed classification cannot leave the old one
    # matching HEAD if the normal writer stops partway through.
    _atomic_json(cdir / CLASSIFICATION_FILE, {
        "format": CLASSIFICATION_FORMAT,
        "persona_id": persisted["persona_id"],
        "level": persisted["level"],
    })
    if extra_staged:
        for rel in extra_staged:
            if rel not in staged_paths:
                staged_paths.append(rel)
    if new_episode is not None:
        ep_rel = _episode_archive_rel(new_episode)
        _atomic_bytes(cdir / ep_rel, _format_episode_md(new_episode))
        if ep_rel not in staged_paths:
            staged_paths.append(ep_rel)
    if pending_event is not None:
        _, ev_rel, event_bytes, already_present = pending_event
        if not already_present:
            _atomic_bytes(cdir / ev_rel, event_bytes)
        if ev_rel not in staged_paths:
            staged_paths.append(ev_rel)

    _atomic_bytes(cdir / "owner_wishes.md", wishes_bytes)
    _atomic_bytes(cdir / "self_core.md", core_bytes)
    _atomic_bytes(cdir / "anchors.md", anchors_bytes)
    _atomic_bytes(cdir / "fluid.md", fluid_bytes)
    _atomic_bytes(cdir / "carrier_log.md", carrier_bytes)
    _atomic_json(cdir / "cabin.json", persisted)

    if init_git:
        _git_cabin(cdir, "init", "--quiet", "--initial-branch=main", "--template=", str(cdir.resolve()), init=True)
    _git_cabin(cdir, "add", "--", *staged_paths)
    if not skip_empty_commit or _git_cabin(cdir, "diff", "--cached", "--name-only", "-z"):
        _git_cabin(cdir, "commit", "--quiet", "--allow-empty", "-m", commit_message)
    head = _git_cabin(cdir, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
    return {**persisted, "head_commit": head}


def _validate_budgets(budgets: dict | None) -> dict:
    budget_cfg = {
        "max_anchors": DEFAULT_MAX_ANCHORS,
        "max_core_chars": DEFAULT_MAX_CORE_CHARS,
        "max_fluid_items": DEFAULT_MAX_FLUID_ITEMS,
        "anchor_half_life_days": DEFAULT_ANCHOR_HALF_LIFE_DAYS,
        "fluid_half_life_days": DEFAULT_FLUID_HALF_LIFE_DAYS,
        "echo_threshold": DEFAULT_ECHO_THRESHOLD,
        "high_resonance": DEFAULT_HIGH_RESONANCE,
    }
    if budgets is not None:
        exact(
            budgets,
            "",
            "max_anchors max_core_chars max_fluid_items anchor_half_life_days "
            "fluid_half_life_days echo_threshold high_resonance",
        )
        budget_cfg.update(budgets)
    require(
        type(budget_cfg["max_anchors"]) is int and 1 <= budget_cfg["max_anchors"] <= 12
        and type(budget_cfg["max_core_chars"]) is int and 64 <= budget_cfg["max_core_chars"] <= 4000
        and type(budget_cfg["max_fluid_items"]) is int and 1 <= budget_cfg["max_fluid_items"] <= 10
        and _finite_pos(budget_cfg["anchor_half_life_days"])
        and _finite_pos(budget_cfg["fluid_half_life_days"])
        and type(budget_cfg["echo_threshold"]) is int and 2 <= budget_cfg["echo_threshold"] <= 10
        and _finite_pos(budget_cfg["high_resonance"], max_val=1.0),
        "invalid persona budget configuration",
    )
    return budget_cfg


def _build_initial_cabin_dict(
    persona_id: str,
    *,
    level: str,
    origin_mode: str,
    predecessor_dormant_id: str | None,
    lineage: str,
    carrier_model: str | None,
    stamp: str,
    budget_cfg: dict,
    owner_wishes: str,
    note: str,
    init_event: str = "init",
) -> dict:
    return {
        "format": CABIN_FORMAT,
        "persona_id": persona_id,
        "level": level,
        "lifecycle": "active",
        "origin_mode": origin_mode,
        "predecessor_dormant_id": predecessor_dormant_id,
        "active_lineage": lineage,
        "carrier_model": carrier_model or lineage,
        "created_at": stamp,
        "updated_at": stamp,
        "budgets": dict(budget_cfg),
        "owner_wishes": owner_wishes.strip(),
        "self_core": "",
        "episodes": [],
        "recent_fluid": [],
        "consolidated_motifs": [],
        "carrier_log": [
            {
                "at": stamp,
                "event": init_event,
                "lineage": lineage,
                "carrier_model": carrier_model or lineage,
                "note": note,
            }
        ],
    }


def create_cabin(
    home: Path | str,
    persona_id: str,
    *,
    lineage: str,
    carrier_model: str | None = None,
    level: str = "private",
    owner_wishes: str = "",
    origin_mode: str = "seeded",
    predecessor_dormant_id: str | None = None,
    imported_history: list | None = None,
    budgets: dict | None = None,
    at: str | None = None,
) -> dict:
    """Create a fresh white-box Markdown + Git persona cabin."""
    _check_new_cabin_id(persona_id)
    require(type(lineage) is str and ids(lineage), "invalid model lineage slug")
    require(carrier_model is None or (type(carrier_model) is str and ids(carrier_model)),
            "invalid carrier_model slug")
    require(level in ORDER, "invalid cabin classification level")
    require(origin_mode in ORIGIN_MODES, "invalid origin_mode")
    require(predecessor_dormant_id is None or (type(predecessor_dormant_id) is str and ids(predecessor_dormant_id)),
            "invalid predecessor_dormant_id")
    # Blueprint §12.6 anti-brainwashing hard guardrail: never dump predecessor
    # first-person chat history into a newborn cabin.
    require(not imported_history,
            "cannot import predecessor first-person history into a new or newborn cabin")
    require(type(owner_wishes) is str and len(owner_wishes) <= 8192, "owner_wishes exceeds 8192 chars")
    stamp = _utc_second() if at is None else at
    require(effective_time(stamp), "invalid creation timestamp")
    _parse_cutoff_dt(stamp, end_of_day=False)

    budget_cfg = _validate_budgets(budgets)
    _screen_for_level({"persona_id": persona_id, "owner_wishes": owner_wishes}, level)

    personas_dir = _personas_root(home, create=True)
    with _locked(personas_dir):
        cdir = _cabin_dir(personas_dir, persona_id)
        require(not cdir.exists(), f"persona cabin already exists: {persona_id}")
        note = (
            f"自休眠前任 {predecessor_dormant_id} 旁零历史新生初始化"
            if origin_mode == "newborn" and predecessor_dormant_id
            else ("零历史新生初始化" if origin_mode == "newborn" else "创建独立个体舱")
        )
        cabin = _build_initial_cabin_dict(
            persona_id,
            level=level,
            origin_mode=origin_mode,
            predecessor_dormant_id=predecessor_dormant_id,
            lineage=lineage,
            carrier_model=carrier_model,
            stamp=stamp,
            budget_cfg=budget_cfg,
            owner_wishes=owner_wishes,
            note=note,
        )
        initial_event = _prepare_cabin_event(cdir, cabin, {
            "kind": "init",
            "at": stamp,
            "data": {
                "level": level,
                "origin_mode": origin_mode,
                "predecessor_dormant_id": predecessor_dormant_id,
                "lineage": lineage,
                "carrier_model": carrier_model or lineage,
                "budgets": dict(budget_cfg),
                "owner_wishes": owner_wishes.strip(),
                "note": note,
            },
        }, init_git=True)
        cdir.mkdir(mode=0o700)
        try:
            saved = _persist_cabin_unlocked(
                cdir,
                cabin,
                commit_message=f"Initialize persona cabin {persona_id} ({origin_mode})",
                prepared_event=initial_event,
                init_git=True,
            )
        except Exception:
            # Persistence may have committed before its acknowledgement failed.
            # Never remove the created directory or its originals in that case.
            raise Invalid(_PUBLICATION_UNKNOWN) from None
        return {
            "status": "created",
            "persona_id": persona_id,
            "level": saved["level"],
            "lifecycle": saved["lifecycle"],
            "origin_mode": saved["origin_mode"],
            "active_lineage": saved["active_lineage"],
            "carrier_model": saved["carrier_model"],
            "head_commit": saved["head_commit"],
        }


def configure_policy(
    home: Path | str,
    *,
    mode: str | None = None,
    global_persona: str | None | object = ...,
    bind_scopes: dict[str, str] | None = None,
    unbind_scopes: list[str] | tuple[str, ...] | None = None,
    mute_scopes: list[str] | tuple[str, ...] | None = None,
    unmute_scopes: list[str] | tuple[str, ...] | None = None,
) -> dict:
    """Update user-configurable persona mounting policy (off | scoped | global)."""
    personas_dir = _personas_root(home, create=True)
    with _locked(personas_dir):
        cfg = _read_policy_unlocked(personas_dir)
        newly_bound: set[str] = set()
        if mode is not None:
            require(mode in MODES, "mode must be off, scoped, or global")
            cfg["mode"] = mode
        if global_persona is not ...:
            require(global_persona is None or (type(global_persona) is str and ids(global_persona)),
                    "invalid global_persona")
            cfg["global_persona"] = global_persona
            if global_persona is not None:
                newly_bound.add(global_persona)
        if bind_scopes:
            require(type(bind_scopes) is dict, "bind_scopes must be a dict")
            for scope, pid in bind_scopes.items():
                require(type(scope) is str and type(pid) is str and ids(scope, pid),
                        "invalid scope or persona_id in bind_scopes")
                cfg["scope_bindings"][scope] = pid
                newly_bound.add(pid)
        if unbind_scopes:
            for scope in unbind_scopes:
                require(type(scope) is str and ids(scope), "invalid scope in unbind_scopes")
                cfg["scope_bindings"].pop(scope, None)
        muted = set(cfg["muted_scopes"])
        if mute_scopes:
            for scope in mute_scopes:
                require(type(scope) is str and ids(scope), "invalid scope in mute_scopes")
                muted.add(scope)
        if unmute_scopes:
            for scope in unmute_scopes:
                require(type(scope) is str and ids(scope), "invalid scope in unmute_scopes")
                muted.discard(scope)
        cfg["muted_scopes"] = sorted(muted)
        require(cfg["mode"] != "global" or cfg["global_persona"] is not None,
                "global mode requires global_persona")

        # Validate only newly bound cabins and cabins actively mounted under the
        # target mode, so emergency shutoff (mode="off") or muting/unbinding a
        # damaged cabin is never blocked by an inactive tampered/dormant entry.
        effective_active: set[str] = set()
        if cfg["mode"] == "global" and cfg["global_persona"] is not None:
            effective_active.add(cfg["global_persona"])
        if cfg["mode"] in ("scoped", "global"):
            for sc, pid in cfg["scope_bindings"].items():
                if sc not in muted:
                    effective_active.add(pid)
        for pid in sorted(newly_bound | effective_active):
            _, cabin, _ = _load_cabin_unlocked(personas_dir, pid, require_intact=True)
            require(cabin["lifecycle"] == "active",
                    f"cannot bind dormant persona cabin: {pid}")
        require(screen(cfg) == "public", "do not store secrets in persona policy")
        _atomic_json(personas_dir / "policy.json", cfg)
        return {"status": "configured", "policy": cfg}


def get_policy(home: Path | str) -> dict:
    personas_dir = _personas_root(home, create=False)
    if not personas_dir.exists():
        return _default_policy()
    with _locked(personas_dir):
        return _read_policy_unlocked(personas_dir)


def _load_cabin_for_mount_unlocked(
    personas_dir: Path,
    persona_id: str,
    max_allowed_level: str | None,
) -> tuple[dict | None, dict | None, dict | None]:
    """Return cabin and integrity, or a minimal refusal before loading content."""
    if max_allowed_level is None:
        # Preserve the existing explicitly trusted, uncapped operator path.
        _, cabin, detail = _load_cabin_unlocked(personas_dir, persona_id, require_intact=False)
        return cabin, detail, None

    meta = _read_cabin_classification_unlocked(personas_dir, persona_id)
    if meta is None:
        return None, None, {
            "status": "unmounted",
            "mounted": False,
            "persona_id": None,
            "reason": "classification_metadata_unavailable",
        }
    if rank(meta["level"]) > rank(max_allowed_level):
        return None, None, {
            "status": "permission_required",
            "mounted": False,
            "persona_id": None,
            "required_level": meta["level"],
            "reason": "cabin_level_exceeds_session_limit",
        }
    try:
        _, cabin, detail = _load_cabin_unlocked(personas_dir, persona_id, require_intact=False)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # Existing full integrity failures must also stop a limited mount;
        # do not disclose paths or a possibly inconsistent cabin identity.
        return None, None, {
            "status": "tampered",
            "mounted": False,
            "persona_id": None,
            "reason": "cabin_integrity_unavailable",
        }
    if cabin["level"] != meta["level"] or cabin["persona_id"] != meta["persona_id"]:
        return None, None, {
            "status": "tampered",
            "mounted": False,
            "persona_id": None,
            "reason": "classification_metadata_mismatch",
        }
    return cabin, detail, None


def _resolve_persona_unlocked(
    personas_dir: Path,
    *,
    scope: str | None = None,
    candidate_lineage: str | None = None,
    max_allowed_level: str | None = None,
) -> tuple[dict, dict | None]:
    cfg = _read_policy_unlocked(personas_dir)
    mode = cfg["mode"]
    if mode == "off":
        return {"status": "unmounted", "mounted": False, "mode": mode, "persona_id": None, "reason": "mode_off"}, None
    if scope is not None and scope in cfg["muted_scopes"]:
        return {
            "status": "unmounted",
            "mounted": False,
            "mode": mode,
            "scope": scope,
            "persona_id": None,
            "reason": "scope_muted",
        }, None
    if mode == "scoped":
        target = cfg["scope_bindings"].get(scope) if scope is not None else None
        if target is None:
            return {
                "status": "unmounted",
                "mounted": False,
                "mode": mode,
                "scope": scope,
                "persona_id": None,
                "reason": "unbound_scope",
            }, None
    else:
        target = (cfg["scope_bindings"].get(scope) if scope is not None else None) or cfg["global_persona"]

    cabin, detail, refusal = _load_cabin_for_mount_unlocked(personas_dir, target, max_allowed_level)
    if refusal is not None:
        return {**refusal, "mode": mode, "scope": scope}, None
    if detail["overall"] != "ok":
        return {
            "status": "tampered",
            "mounted": False,
            "mode": mode,
            "scope": scope,
            "persona_id": target,
            "reason": detail["reason"],
        }, None
    if cabin["lifecycle"] != "active":
        return {
            "status": "dormant",
            "mounted": False,
            "mode": mode,
            "scope": scope,
            "persona_id": target,
            "reason": "cabin_dormant",
        }, None
    if candidate_lineage is not None and candidate_lineage != cabin["active_lineage"]:
        return {
            "status": "handover_required",
            "mounted": False,
            "mode": mode,
            "scope": scope,
            "persona_id": target,
            "cabin_level": cabin["level"],
            "active_lineage": cabin["active_lineage"],
            "candidate_lineage": candidate_lineage,
            "reason": "lineage_mismatch_requires_owner_audition",
        }, None
    return {
        "status": "ready",
        "mounted": True,
        "mode": mode,
        "scope": scope,
        "persona_id": target,
        "cabin_level": cabin["level"],
        "active_lineage": cabin["active_lineage"],
        "carrier_model": cabin["carrier_model"],
        "origin_mode": cabin["origin_mode"],
        "head_commit": cabin.get("head_commit"),
    }, cabin


def resolve_persona(
    home: Path | str,
    *,
    scope: str | None = None,
    candidate_lineage: str | None = None,
    max_allowed_level: str | None = None,
) -> dict:
    """Resolve whether and which persona cabin mounts for ``scope`` (zero self-voting)."""
    require(scope is None or (type(scope) is str and ids(scope)), "invalid scope")
    require(candidate_lineage is None or (type(candidate_lineage) is str and ids(candidate_lineage)),
            "invalid candidate_lineage")
    require(max_allowed_level is None or max_allowed_level in ORDER, "invalid max_allowed_level")
    personas_dir = _personas_root(home, create=False)
    if not personas_dir.exists():
        return {"status": "unmounted", "mounted": False, "mode": "off", "persona_id": None, "reason": "mode_off"}
    with _locked(personas_dir):
        resolution, _ = _resolve_persona_unlocked(
            personas_dir,
            scope=scope,
            candidate_lineage=candidate_lineage,
            max_allowed_level=max_allowed_level,
        )
        return resolution


def inspect_cabin(home: Path | str, persona_id: str | None = None) -> dict:
    """Inspect all cabins + policy, or one specific cabin including tamper integrity."""
    personas_dir = _personas_root(home, create=False)
    if not personas_dir.exists():
        require(persona_id is None, f"unknown persona cabin: {persona_id}")
        return {"policy": _default_policy(), "cabins": []}
    with _locked(personas_dir):
        policy = _read_policy_unlocked(personas_dir)
        if persona_id is not None:
            _, cabin, detail = _load_cabin_unlocked(personas_dir, persona_id, require_intact=False)
            return {
                "persona_id": cabin["persona_id"],
                "integrity": detail["overall"],
                "self_core_integrity": detail["self_core"],
                "owner_wishes_integrity": detail["owner_wishes"],
                "tamper_reason": detail["reason"],
                "lifecycle": cabin["lifecycle"],
                "origin_mode": cabin["origin_mode"],
                "predecessor_dormant_id": cabin["predecessor_dormant_id"],
                "level": cabin["level"],
                "active_lineage": cabin["active_lineage"],
                "carrier_model": cabin["carrier_model"],
                "episodes_total": len(cabin["episodes"]),
                "recent_fluid_total": len(cabin["recent_fluid"]),
                "consolidated_motifs_total": len(cabin["consolidated_motifs"]),
                "has_owner_wishes": bool(cabin["owner_wishes"]),
                "self_core_chars": len(cabin["self_core"]),
                "budgets": cabin["budgets"],
                "head_commit": cabin.get("head_commit"),
            }
        cabins = []
        for entry in sorted(personas_dir.iterdir(), key=lambda p: p.name):
            if entry.name in ("persona.lock", "policy.json") or entry.name.startswith("."):
                continue
            if entry.is_dir() and (entry / "cabin.json").exists():
                _, cabin, detail = _load_cabin_unlocked(personas_dir, entry.name, require_intact=False)
                cabins.append({
                    "persona_id": cabin["persona_id"],
                    "integrity": detail["overall"],
                    "tamper_reason": detail["reason"],
                    "level": cabin["level"],
                    "lifecycle": cabin["lifecycle"],
                    "origin_mode": cabin["origin_mode"],
                    "active_lineage": cabin["active_lineage"],
                    "carrier_model": cabin["carrier_model"],
                    "episodes_total": len(cabin["episodes"]),
                    "head_commit": cabin.get("head_commit"),
                })
        return {"policy": policy, "cabins": cabins}


def set_owner_wishes(
    home: Path | str,
    persona_id: str,
    wishes: str,
    *,
    at: str | None = None,
) -> dict:
    """Update external read-only ``owner_wishes.md`` without altering ``self_core``."""
    require(type(wishes) is str and len(wishes) <= 8192, "owner_wishes exceeds 8192 chars")
    stamp = _utc_second() if at is None else at
    require(effective_time(stamp), "invalid timestamp")
    _parse_cutoff_dt(stamp, end_of_day=False)
    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, _ = _load_cabin_unlocked(
            personas_dir,
            persona_id,
            require_intact=True,
            allow_wishes_override=True,
        )
        frontier = _ordinary_frontier(cdir, cabin)
        require(cabin["lifecycle"] == "active", "dormant persona cabin is sealed")
        _screen_for_level({"owner_wishes": wishes}, cabin["level"])
        cabin["owner_wishes"] = wishes.strip()
        cabin["updated_at"] = stamp
        saved = _persist_cabin_unlocked(
            cdir,
            cabin,
            commit_message=f"Update external owner_wishes for {persona_id}",
            frontier=frontier,
            event_record={
                "kind": "wishes",
                "at": stamp,
                "data": {"owner_wishes": wishes.strip()},
            },
        )
        return {
            "status": "updated",
            "persona_id": persona_id,
            "has_owner_wishes": bool(saved["owner_wishes"]),
            "head_commit": saved["head_commit"],
        }


def restore_untampered_core(home: Path | str, persona_id: str) -> dict:
    """Restore ``self_core.md`` and ``owner_wishes.md`` from verified canonical digests."""
    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, detail = _load_cabin_unlocked(personas_dir, persona_id, require_intact=False)
        if detail["overall"] == "ok":
            return {
                "status": "already_intact",
                "persona_id": persona_id,
                "restored_files": [],
                "head_commit": cabin.get("head_commit"),
            }
        core_bytes = _format_core_md(cabin["self_core"])
        wishes_bytes = _format_wishes_md(cabin["owner_wishes"])
        require(
            sha(core_bytes) == cabin["self_core_file_sha256"]
            and sha(wishes_bytes) == cabin["owner_wishes_file_sha256"],
            "cabin manifest digest mismatch; manual Git recovery required",
        )
        restored_files = []
        if detail["self_core"] != "ok":
            _atomic_bytes(cdir / "self_core.md", core_bytes)
            restored_files.append("self_core.md")
        if detail["owner_wishes"] != "ok":
            _atomic_bytes(cdir / "owner_wishes.md", wishes_bytes)
            restored_files.append("owner_wishes.md")
        return {
            "status": "restored",
            "persona_id": persona_id,
            "restored_files": restored_files,
            "head_commit": cabin.get("head_commit"),
        }


def _stage_fluid_entry(
    cabin: dict,
    item: dict,
    *,
    default_session: str | None = None,
    default_at: str | None = None,
    default_device_id: str | None = None,
):
    exact(item, "motif statement", "session_id recorded_at resonance device_id")
    motif = item["motif"]
    stmt = item["statement"]
    sid = item.get("session_id", default_session)
    when = item.get("recorded_at", default_at)
    dev = item.get("device_id", default_device_id)
    res = item.get("resonance", 0.65)
    require(type(motif) is str and ids(motif), "invalid fluid motif ID")
    require(text(stmt) and len(stmt.strip()) <= 240, "fluid statement must be 1..240 non-empty chars")
    require(type(sid) is str and ids(sid), "fluid entry requires valid session_id")
    require(type(when) is str and effective_time(when), "fluid entry requires valid recorded_at")
    _require_not_before_birth(cabin, when)
    require(dev is None or (type(dev) is str and ids(dev)), "invalid fluid device_id")
    require(_finite_pos(res, max_val=1.0), "resonance must be a finite number in (0.0, 1.0]")
    for phrase in _FENCE_SITTING_PHRASES:
        require(phrase not in stmt, "fluid leaning rejects fence-sitting boilerplate")
    _screen_for_level(item, cabin["level"])
    clean_stmt = stmt.strip()
    new_dt = _parse_cutoff_dt(when, end_of_day=False)
    for existing in cabin["recent_fluid"]:
        if existing["motif"] == motif:
            if sid not in existing["sessions"]:
                existing["sessions"].append(sid)
            if dev is not None:
                devs = existing.setdefault("devices", [])
                if dev not in devs:
                    devs.append(dev)
            first_dt = _parse_cutoff_dt(existing["first_seen"], end_of_day=False)
            last_dt = _parse_cutoff_dt(existing["last_seen"], end_of_day=False)
            if new_dt < first_dt:
                existing["first_seen"] = when
            if new_dt >= last_dt:
                existing["last_seen"] = when
                existing["statement"] = clean_stmt
            existing["resonance"] = round(max(float(existing["resonance"]), float(res)), 4)
            return existing
    created = {
        "motif": motif,
        "statement": clean_stmt,
        "sessions": [sid],
        "first_seen": when,
        "last_seen": when,
        "resonance": round(float(res), 4),
    }
    if dev is not None:
        created["devices"] = [dev]
    cabin["recent_fluid"].append(created)
    return created


def record_interaction(home: Path | str, persona_id: str, payload: dict) -> dict:
    """Append a verbatim episodic anchor to disk archive and/or stage fluid leanings."""
    require(type(payload) is dict, "interaction payload must be a JSON object")
    exact(
        payload,
        "session_id recorded_at",
        "episode fluid lineage carrier_model source_persona_id device_id harness",
    )
    sid = payload["session_id"]
    when = payload["recorded_at"]
    dev_id = payload.get("device_id")
    harness = payload.get("harness")
    require(type(sid) is str and ids(sid), "invalid session_id")
    require(effective_time(when), "invalid recorded_at")
    require(dev_id is None or (type(dev_id) is str and ids(dev_id)), "invalid device_id")
    require(harness is None or (type(harness) is str and ids(harness)), "invalid harness")
    has_ep = "episode" in payload and payload["episode"] is not None
    has_fluid = "fluid" in payload and payload["fluid"] is not None
    require(has_ep or has_fluid, "provide episode and/or fluid in record_interaction")

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        frontier = _ordinary_frontier(cdir, cabin)
        require(cabin["lifecycle"] == "active", "cannot record into a dormant persona cabin")
        _require_not_before_birth(cabin, when)
        src_pid = payload.get("source_persona_id")
        require(src_pid in (None, persona_id),
                "anti-brainwashing guardrail: cannot import episodes from another persona_id")
        lineage = payload.get("lineage")
        if lineage is not None:
            require(type(lineage) is str and ids(lineage), "invalid lineage")
            require(lineage == cabin["active_lineage"],
                    "lineage mismatch: complete owner handover audition before writing with a new lineage")
        carrier_model = payload.get("carrier_model")
        if carrier_model is not None:
            require(type(carrier_model) is str and ids(carrier_model), "invalid carrier_model")
        if has_fluid:
            require(
                type(payload["fluid"]) is list and len(payload["fluid"]) <= 8,
                "fluid must be a list of up to 8 items",
            )

        _screen_for_level(payload, cabin["level"])

        new_ep = None
        if has_ep:
            ep_in = payload["episode"]
            exact(ep_in, "episode_id topic user_turn ai_turn", "reflection resonance")
            eid = ep_in["episode_id"]
            require(type(eid) is str and ids(eid), "invalid episode_id")
            require(text(ep_in["topic"]) and len(ep_in["topic"].strip()) <= 120, "invalid episode topic")
            require(text(ep_in["user_turn"]) and len(ep_in["user_turn"].strip()) <= 320,
                    "user_turn must be 1..320 non-empty chars")
            require(text(ep_in["ai_turn"]) and len(ep_in["ai_turn"].strip()) <= 360,
                    "ai_turn must be 1..360 non-empty chars")
            refl = ep_in.get("reflection", "")
            require(type(refl) is str and len(refl.strip()) <= 240, "reflection exceeds 240 chars")
            res = ep_in.get("resonance", 0.70)
            require(_finite_pos(res, max_val=1.0), "resonance must be a finite number in (0.0, 1.0]")
            clean_topic = ep_in["topic"].strip()
            clean_user = ep_in["user_turn"].strip()
            clean_ai = ep_in["ai_turn"].strip()
            clean_refl = refl.strip()
            clean_res = round(float(res), 4)

            for existing in cabin["episodes"]:
                if existing["episode_id"] == eid:
                    require(
                        existing["session_id"] == sid
                        and existing["recorded_at"] == when
                        and existing["topic"] == clean_topic
                        and existing["user_turn"] == clean_user
                        and existing["ai_turn"] == clean_ai
                        and (not clean_refl or existing["reflection"] == clean_refl)
                        and ("resonance" not in ep_in or existing["resonance"] == clean_res)
                        and (dev_id is None or existing.get("device_id") == dev_id)
                        and (harness is None or existing.get("harness") == harness),
                        "episode_id already used with different content",
                    )
                    require(
                        not payload.get("fluid")
                        and (carrier_model is None or carrier_model == cabin["carrier_model"]),
                        "duplicate episode_id retry cannot bundle unrecorded fluid or carrier_model changes",
                    )
                    require(not frontier.pending, _RECONCILE_FIRST)
                    return {
                        "status": "already_recorded",
                        "persona_id": persona_id,
                        "episode_id": eid,
                        "head_commit": cabin.get("head_commit"),
                    }

            new_ep = {
                "seq": len(cabin["episodes"]) + 1,
                "episode_id": eid,
                "session_id": sid,
                "recorded_at": when,
                "topic": clean_topic,
                "user_turn": clean_user,
                "ai_turn": clean_ai,
                "reflection": clean_refl,
                "resonance": clean_res,
            }
            if dev_id is not None:
                new_ep["device_id"] = dev_id
            if harness is not None:
                new_ep["harness"] = harness

        if carrier_model is not None and carrier_model != cabin["carrier_model"]:
            cabin["carrier_model"] = carrier_model
            cabin["carrier_log"].append({
                "at": when,
                "event": "same_lineage_carrier_shift",
                "lineage": cabin["active_lineage"],
                "carrier_model": carrier_model,
                "note": "同谱系载体型号平滑切换",
            })

        if new_ep is not None:
            cabin["episodes"].append(new_ep)

        staged_motifs = []
        if has_fluid:
            fluid_list = payload["fluid"]
            require(type(fluid_list) is list and len(fluid_list) <= 8, "fluid must be a list of up to 8 items")
            for f_item in fluid_list:
                entry = _stage_fluid_entry(
                    cabin, f_item, default_session=sid, default_at=when, default_device_id=dev_id,
                )
                staged_motifs.append(entry["motif"])

        ev_data = {"session_id": sid}
        if dev_id is not None:
            ev_data["device_id"] = dev_id
        if harness is not None:
            ev_data["harness"] = harness
        if carrier_model is not None:
            ev_data["carrier_model"] = carrier_model
        if new_ep is not None:
            ev_data["episode"] = {k: v for k, v in new_ep.items() if k != "seq"}
        if has_fluid:
            ev_data["fluid"] = list(payload["fluid"])

        cabin["updated_at"] = when
        saved = _persist_cabin_unlocked(
            cdir,
            cabin,
            commit_message=f"Record interaction in {persona_id} (session {sid})",
            new_episode=new_ep,
            frontier=frontier,
            event_record={"kind": "record", "at": when, "data": ev_data},
        )
        return {
            "status": "recorded",
            "persona_id": persona_id,
            "episode_id": new_ep["episode_id"] if new_ep else None,
            "staged_motifs": staged_motifs,
            "episodes_total": len(saved["episodes"]),
            "head_commit": saved["head_commit"],
        }


def _rank_active_anchors(cabin: dict, reference_day: str) -> list[dict]:
    half_life = float(cabin["budgets"]["anchor_half_life_days"])
    max_anchors = int(cabin["budgets"]["max_anchors"])
    scored = []
    for ep in cabin["episodes"]:
        elapsed = _days_elapsed(ep["recorded_at"], reference_day)
        if elapsed is None:
            continue
        salience = float(ep["resonance"]) * (2.0 ** (-elapsed / half_life))
        scored.append((round(salience, 9), ep["seq"], ep))
    scored.sort(key=lambda row: (-row[0], -row[1]))
    chosen = [{**row[2], "salience": round(row[0], 6)} for row in scored[:max_anchors]]
    chosen.sort(key=lambda ep: ep["seq"])
    return chosen


def _rank_active_fluid(cabin: dict, reference_day: str) -> list[dict]:
    half_life = float(cabin["budgets"]["fluid_half_life_days"])
    echo_threshold = int(cabin["budgets"]["echo_threshold"])
    high_res = float(cabin["budgets"]["high_resonance"])
    out = []
    for item in cabin["recent_fluid"]:
        elapsed = _days_elapsed(item["last_seen"], reference_day)
        if elapsed is None:
            continue
        weight = float(item["resonance"]) * (2.0 ** (-elapsed / half_life))
        if weight < DEFAULT_FLUID_MIN_WEIGHT:
            continue
        promotable = len(item["sessions"]) >= echo_threshold or float(item["resonance"]) >= high_res
        out.append({
            **item,
            "decayed_weight": round(weight, 6),
            "echo_count": len(item["sessions"]),
            "promotable": promotable,
        })
    out.sort(key=lambda x: (-int(x["promotable"]), -x["decayed_weight"], x["motif"]))
    return out


def build_reflect_package(home: Path | str, persona_id: str, *, day: str) -> dict:
    """Build goal-oriented soft-guidance offline Reflect prompt and promotable fluid set."""
    require(effective_time(day), "invalid reference day")
    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        _, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        require(cabin["lifecycle"] == "active", "dormant persona cabin cannot run Reflect")
        anchors = _rank_active_anchors(cabin, day)
        fluid = _rank_active_fluid(cabin, day)
        promotable = [item for item in fluid if item["promotable"]]
        max_chars = cabin["budgets"]["max_core_chars"]
        prompt_lines = [
            f"你是独立个体 `{persona_id}`（绑定模型谱系 `{cabin['active_lineage']}`）。",
            "请以第一人称（「我」）审视自己近期的亲历互动片段、心境流体与使用者的外部寄语，执行离线自我消化（Reflect）：",
            f"1. 仅当下方存在已达跨会话回响或高共鸣门槛的 `promotable` 母题时，方可将其自然融合进你的慢变自我内核 `new_self_core`（上限 {max_chars} 字）；单次偶然兴起的新念头请继续留在 `new_fluid` 观察。",
            "2. 【反巴纳姆与反端水软引导】：严禁把“简洁、严谨、实证、高效、诚实守信”等有客观优劣标准的岗位纪律写进自我内核（工作规范属于公共 `AGENTS.md`）；严禁写“两边都好 / 视情况而定”的端水套话。只保留真正属于你的审美偏心、意象母题、叙事节奏、幽默分寸与相处温度。",
            "3. 【谈心而非改脑】：若存在《使用者的寄语》，请将其视作对方对你的真诚期待，由你按自身性格自主理解与回应，绝不伪造从未发生过的过往经历。",
        ]
        return {
            "status": "reflect_ready",
            "persona_id": persona_id,
            "cabin_level": cabin["level"],
            "active_lineage": cabin["active_lineage"],
            "day": day,
            "current_self_core": cabin["self_core"],
            "owner_wishes": cabin["owner_wishes"],
            "active_anchors": anchors,
            "active_fluid": fluid,
            "promotable_motifs": [item["motif"] for item in promotable],
            "max_core_chars": max_chars,
            "soft_guidance_prompt": "\n".join(prompt_lines),
        }


def _validate_reflection_shape(data: dict) -> tuple[list[str], list[dict] | None]:
    require(type(data) is dict, "reflection must be a JSON object")
    exact(data, "lineage new_self_core promoted_motifs", "new_fluid session_id")
    lineage = data["lineage"]
    promoted = data["promoted_motifs"]
    require(type(lineage) is str and ids(lineage), "invalid lineage")
    require(
        type(promoted) is list and all(type(m) is str and ids(m) for m in promoted)
        and len(promoted) == len(set(promoted)),
        "promoted_motifs must be a list of unique motif IDs",
    )
    nf = data.get("new_fluid")
    if nf is not None:
        require(type(nf) is list and len(nf) <= 8,
                "new_fluid must be a list of up to 8 items")
        require(all(type(item) is dict for item in nf), "new_fluid entries must be JSON objects")
    return promoted, nf


def _validate_reflection(cabin: dict, data: dict, at: str) -> tuple[str, list[str], list[dict] | None]:
    """Check the same promotion contract at each write or causal replay frontier."""
    promoted, nf = _validate_reflection_shape(data)
    require(data["lineage"] == cabin["active_lineage"],
            "only the cabin's bound active_lineage may consolidate its self_core")
    cleaned_core = validate_subjective_core(
        data["new_self_core"], max_chars=int(cabin["budgets"]["max_core_chars"]),
    )
    active_fluid = {item["motif"]: item for item in _rank_active_fluid(cabin, at)}
    if cleaned_core != cabin["self_core"]:
        require(bool(promoted),
                "updating self_core requires at least one promotable motif from recent_fluid")
    for motif in promoted:
        require(motif in active_fluid and active_fluid[motif]["promotable"],
                f"motif {motif} has not reached multi-session echo or high-resonance threshold")
    promoted_set = set(promoted)
    if nf is not None:
        for f_item in nf:
            motif = f_item.get("motif")
            require(type(motif) is str and ids(motif), "invalid fluid motif ID")
            require(motif not in promoted_set,
                    "promoted motif cannot be simultaneously re-staged in new_fluid")
    return cleaned_core, promoted, nf


def _apply_reflection_state(cabin: dict, data: dict, at: str) -> tuple[str, list[str], list[dict] | None]:
    """Apply only a validated Reflect, preserving every legitimate causal promotion."""
    cleaned_core, promoted, nf = _validate_reflection(cabin, data, at)
    if promoted:
        promoted_set = set(promoted)
        remaining = []
        for entry in cabin["recent_fluid"]:
            if entry["motif"] in promoted_set:
                # Each distinct causal Reflect records its own legitimate promotion.
                cabin["consolidated_motifs"].append({**entry, "promoted_at": at})
            else:
                remaining.append(entry)
        cabin["recent_fluid"] = remaining
    if nf is not None:
        sid = data.get("session_id")
        for f_item in nf:
            _stage_fluid_entry(cabin, f_item, default_session=sid, default_at=at)
    cabin["self_core"] = cleaned_core
    cabin["updated_at"] = at
    return cleaned_core, promoted, nf


def apply_reflection(home: Path | str, persona_id: str, reflection: dict, *, day: str) -> dict:
    """Validate and commit an offline Reflect consolidation from the bound lineage model."""
    require(effective_time(day), "invalid reference day")
    _validate_reflection_shape(reflection)
    lineage = reflection["lineage"]

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        frontier = _ordinary_frontier(cdir, cabin)
        require(cabin["lifecycle"] == "active", "dormant persona cabin cannot apply Reflect")
        require(lineage == cabin["active_lineage"],
                "only the cabin's bound active_lineage may consolidate its self_core")
        _screen_for_level(reflection, cabin["level"])
        cleaned_core, promoted, nf = _apply_reflection_state(cabin, reflection, day)
        refl_event = {
            "lineage": lineage,
            "new_self_core": cleaned_core,
            "promoted_motifs": list(promoted),
        }
        if nf is not None:
            refl_event["new_fluid"] = list(nf)
        if reflection.get("session_id") is not None:
            refl_event["session_id"] = reflection["session_id"]
        saved = _persist_cabin_unlocked(
            cdir,
            cabin,
            commit_message=f"Consolidate persona Reflect for {persona_id} at {day}",
            frontier=frontier,
            event_record={"kind": "reflect", "at": day, "data": refl_event},
        )
        return {
            "status": "consolidated",
            "persona_id": persona_id,
            "self_core_chars": len(saved["self_core"]),
            "promoted_motifs": promoted,
            "remaining_fluid": len(saved["recent_fluid"]),
            "head_commit": saved["head_commit"],
        }


def inherit_session_taint(current_taint: str, *read_slice_levels: str) -> str:
    """Monotonically raise session taint when a persona reads non-public slices."""
    require(current_taint in ORDER, "invalid current_taint level")
    for lvl in read_slice_levels:
        require(lvl in ORDER, "invalid slice classification level")
    return highest(current_taint, *read_slice_levels) if read_slice_levels else current_taint


def _render_cabin_unlocked(
    cabin: dict,
    *,
    day: str,
    workspace_rules_text: str = "",
    current_taint: str = "public",
    read_slice_levels: tuple[str, ...] = (),
) -> dict:
    persona_id = cabin["persona_id"]
    anchors = _rank_active_anchors(cabin, day)
    max_fluid = int(cabin["budgets"]["max_fluid_items"])
    fluid = _rank_active_fluid(cabin, day)[:max_fluid]
    effective_taint = inherit_session_taint(current_taint, cabin["level"], *read_slice_levels)

    work_lines = [
        "[公共工位工作纪律与客观世界事实]",
        "边界声明：本区块仅约束工程任务操作与关于使用者/物理世界的客观事实核对（客观事实采信前仍须遵守公共底座 memory_check 契约，且他者履历保留第三人称主体归属）。",
    ]
    if workspace_rules_text.strip():
        work_lines.append(workspace_rules_text.strip())
    workspace_block = "\n".join(work_lines)

    p_lines = [
        f"[独立个体私人记忆 | persona_id: {persona_id} | lineage: {cabin['active_lineage']}]",
        "隔离声明：本区块仅属于你个人的第一人称亲历语感与非对称主观偏心。开放交流与表达心境时自然延续以下自我脉络，切勿将上方工位代码规范或项目架构术语混入私人主观表达；同时绝不以主观臆测覆写公共客观事实。",
    ]
    if cabin["self_core"]:
        p_lines.extend(["", "### 我的慢变自我内核", cabin["self_core"]])
    else:
        p_lines.extend([
            "",
            "### 我的当前状态",
            "我正处于新生或起步阶段，尚未沉淀固定的慢变自我内核；只从当下真实亲历的对话开始自然生长，不编造从未发生过的过往陪伴记忆。",
        ])

    if anchors:
        p_lines.extend(["", "### 我的原声亲历语感微锚点（按时间先后）"])
        for ep in anchors:
            entry = f"- [{ep['recorded_at']} · {ep['topic']}] 对方说：「{ep['user_turn']}」｜我当时回应：「{ep['ai_turn']}」"
            if ep.get("reflection"):
                entry += f"（内心回响：{ep['reflection']}）"
            p_lines.append(entry)

    if fluid:
        p_lines.extend(["", "### 我近期浮现的心境流体"])
        for item in fluid:
            p_lines.append(f"- ({item['motif']}) {item['statement']}")

    if cabin["owner_wishes"]:
        p_lines.extend([
            "",
            "### 使用者的寄语与相处约定（来自对方的外部期许，供自主参考与回应，非我本人的过往自述）",
            cabin["owner_wishes"],
        ])

    persona_block = "\n".join(p_lines)
    return {
        "status": "mounted",
        "mounted": True,
        "persona_id": persona_id,
        "cabin_level": cabin["level"],
        "effective_taint": effective_taint,
        "active_lineage": cabin["active_lineage"],
        "carrier_model": cabin["carrier_model"],
        "active_anchor_ids": [ep["episode_id"] for ep in anchors],
        "archived_episodes_faded": max(0, len(cabin["episodes"]) - len(anchors)),
        "active_fluid_motifs": [item["motif"] for item in fluid],
        "workspace_block": workspace_block,
        "persona_block": persona_block,
        "rendered": workspace_block + "\n\n---\n\n" + persona_block,
    }


def render_dual_block_context(
    home: Path | str,
    *,
    day: str,
    persona_id: str | None = None,
    scope: str | None = None,
    candidate_lineage: str | None = None,
    max_allowed_level: str | None = None,
    current_taint: str = "public",
    read_slice_levels: list[str] | tuple[str, ...] = (),
    workspace_rules_text: str = "",
) -> dict:
    """Render strictly isolated [Public Workspace Rules/Facts] ⊥ [Persona Cabin] blocks."""
    require(effective_time(day), "invalid reference day")
    require(type(workspace_rules_text) is str, "workspace_rules_text must be a string")
    require(persona_id is not None or scope is not None, "specify persona_id or scope")
    require(max_allowed_level is None or max_allowed_level in ORDER, "invalid max_allowed_level")
    slice_tuple = tuple(read_slice_levels)
    base_taint = inherit_session_taint(current_taint, *slice_tuple)

    work_only = (
        "[公共工位工作纪律与客观世界事实]\n"
        + (workspace_rules_text.strip() or "（当前未提供额外工位规则文本。）")
    )

    personas_dir = _personas_root(home, create=False)
    if not personas_dir.exists():
        if max_allowed_level is None:
            require(persona_id is None, f"unknown persona cabin: {persona_id}")
        return {
            "status": "unmounted",
            "mounted": False,
            "reason": "classification_metadata_unavailable" if persona_id is not None else "mode_off",
            "persona_id": None,
            "effective_taint": base_taint,
            "workspace_block": work_only,
            "persona_block": None,
            "rendered": work_only,
        }

    with _locked(personas_dir):
        if persona_id is None:
            resolution, cabin = _resolve_persona_unlocked(
                personas_dir,
                scope=scope,
                candidate_lineage=candidate_lineage,
                max_allowed_level=max_allowed_level,
            )
            if not resolution["mounted"] or cabin is None:
                out = {
                    "status": resolution["status"],
                    "mounted": False,
                    "reason": resolution["reason"],
                    "persona_id": resolution.get("persona_id"),
                    "effective_taint": base_taint,
                    "workspace_block": work_only,
                    "persona_block": None,
                    "rendered": work_only,
                }
                if "required_level" in resolution:
                    out["required_level"] = resolution["required_level"]
                return out
        else:
            cabin, detail, refusal = _load_cabin_for_mount_unlocked(
                personas_dir, persona_id, max_allowed_level,
            )
            if refusal is not None:
                return {
                    **refusal,
                    "effective_taint": base_taint,
                    "workspace_block": work_only,
                    "persona_block": None,
                    "rendered": work_only,
                }
            require(
                detail["overall"] == "ok",
                f"persona cabin integrity tampered ({detail['reason']}); restore or resolve before mounting",
            )
            require(cabin["lifecycle"] == "active", "dormant persona cabin cannot be mounted")
            if candidate_lineage is not None:
                require(candidate_lineage == cabin["active_lineage"],
                        "lineage mismatch: run handover audition before mounting across lineages")

        return _render_cabin_unlocked(
            cabin,
            day=day,
            workspace_rules_text=workspace_rules_text,
            current_taint=current_taint,
            read_slice_levels=slice_tuple,
        )


def export_objective_experience(home: Path | str, persona_id: str, payload: dict) -> dict:
    """One-way perspective-duality export: strip 1st-person emotion into an attributed Layer-3 capture payload."""
    require(type(payload) is dict, "export payload must be a JSON object")
    exact(payload, "export_id recorded_at kind summary evidence", "episode_id target_level")
    export_id = payload["export_id"]
    when = payload["recorded_at"]
    kind = payload["kind"]
    summary = payload["summary"]
    evidence = payload["evidence"]
    episode_id = payload.get("episode_id")
    target_level = payload.get("target_level")

    require(type(export_id) is str and ids(export_id), "invalid export_id")
    require(effective_time(when), "invalid recorded_at")
    require(kind in ("experience", "observation"), "kind must be experience or observation")
    require(target_level is None or target_level in ORDER, "invalid target_level")
    require(text(summary) and len(summary.strip()) <= 500, "summary must be 1..500 non-empty chars")
    require(text(evidence) and len(evidence.strip()) <= 500, "evidence must be 1..500 non-empty chars")
    require(_THIRD_PERSON_LEAK_RE.search(summary) is None and _THIRD_PERSON_LEAK_RE.search(evidence) is None,
            "perspective-duality export must strip first-person pronouns into neutral third-person facts")

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        _, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        detected = _screen_for_level(payload, cabin["level"])
        min_level = highest(cabin["level"], detected)
        if target_level is not None:
            require(rank(target_level) >= rank(min_level),
                    "cannot export persona experience to a lower classification partition")
        if episode_id is not None:
            require(type(episode_id) is str and ids(episode_id), "invalid episode_id")
            require(any(ep["episode_id"] == episode_id for ep in cabin["episodes"]),
                    "referenced episode_id not found in persona cabin")
        attribution = f"persona:{persona_id}"
        label = "客观协作试错履历" if kind == "experience" else "已验证观察与观点记录"
        cite = f" | 关联个体归档: {episode_id}" if episode_id else ""
        formatted = (
            f"[视角二象性客观投递 | 主体归属: {attribution} | 载体谱系: {cabin['active_lineage']} | "
            f"源舱密级: {cabin['level']} | 时间: {when} | 类型: {label}{cite}]\n"
            f"客观记录: 个体 {persona_id} {summary.strip()}\n"
            f"结果与依据: {evidence.strip()}"
        )
        return {
            "status": "layer3_capture_ready",
            "firewall": "layer3_only_no_direct_layer2_write",
            "attribution": attribution,
            "source_level": cabin["level"],
            "content_level": detected,
            "minimum_target_level": min_level,
            "capture_request": {
                "action": "capture",
                "id": export_id,
                "context": PERSPECTIVE_CONTEXT,
                "text": formatted,
            },
        }


def prepare_handover_audition(
    home: Path | str,
    persona_id: str,
    *,
    candidate_lineage: str,
    candidate_model: str | None = None,
    day: str,
    scenarios: list[str] | tuple[str, ...] | None = None,
) -> dict:
    """Prepare a 2-3 open-scenario continuation audition package for human owner judgment."""
    require(type(candidate_lineage) is str and ids(candidate_lineage), "invalid candidate_lineage")
    require(candidate_model is None or (type(candidate_model) is str and ids(candidate_model)),
            "invalid candidate_model")
    require(effective_time(day), "invalid day")
    chosen_scenarios = list(DEFAULT_AUDITION_SCENARIOS if scenarios is None else scenarios)
    require(
        2 <= len(chosen_scenarios) <= 3
        and all(text(s) and len(s.strip()) <= 240 for s in chosen_scenarios),
        "handover audition requires 2..3 non-empty open micro-scenarios",
    )

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        _, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        require(cabin["lifecycle"] == "active", "dormant cabin must be woken before handover")
        if candidate_lineage == cabin["active_lineage"]:
            return {
                "status": "same_lineage_direct_inherit",
                "persona_id": persona_id,
                "active_lineage": cabin["active_lineage"],
                "candidate_lineage": candidate_lineage,
                "audition_required": False,
            }
        ticket = sha(stable([
            HANDOVER_CONTEXT,
            persona_id,
            cabin["active_lineage"],
            candidate_lineage,
            cabin.get("head_commit"),
            cabin["self_core_file_sha256"],
            cabin["owner_wishes_file_sha256"],
        ]))
        mounted = _render_cabin_unlocked(cabin, day=day)

    return {
        "status": "audition_prepared",
        "audition_required": True,
        "persona_id": persona_id,
        "cabin_level": cabin["level"],
        "previous_lineage": mounted["active_lineage"],
        "candidate_lineage": candidate_lineage,
        "candidate_model": candidate_model or candidate_lineage,
        "ticket": ticket,
        "mounted_persona_context": mounted["persona_block"],
        "scenarios": [s.strip() for s in chosen_scenarios],
        "owner_instruction": (
            "请让候选新模型挂载 mounted_persona_context 对上述 2–3 个开放无标准微场景各生成约百字回应，由人类使用者盲读终审："
            "若神韵自然延续则裁决 adopt；若像他人在硬演则裁决 newborn（老舱原地封存 dormant，新模型开启零历史新生舱）。"
        ),
    }


def resolve_handover(
    home: Path | str,
    persona_id: str,
    *,
    ticket: str,
    decision: str,
    candidate_lineage: str,
    candidate_model: str | None = None,
    new_persona_id: str | None = None,
    owner_note: str = "",
    carry_owner_wishes: bool = False,
    rebind_policy: bool = True,
    day: str,
) -> dict:
    """Execute the human owner's cross-lineage handover verdict (adopt vs. dormant + zero-history newborn)."""
    require(text(ticket) and len(ticket) == 64, "valid audition ticket required")
    require(decision in ("adopt", "newborn"), "decision must be adopt or newborn")
    require(type(candidate_lineage) is str and ids(candidate_lineage), "invalid candidate_lineage")
    require(candidate_model is None or (type(candidate_model) is str and ids(candidate_model)),
            "invalid candidate_model")
    require(effective_time(day), "invalid day")
    require(type(owner_note) is str and len(owner_note) <= 500, "owner_note exceeds 500 chars")

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        frontier = _ordinary_frontier(cdir, cabin)
        require(cabin["lifecycle"] == "active", "persona cabin is already dormant")
        _require_not_before_birth(cabin, day)
        require(candidate_lineage != cabin["active_lineage"],
                "candidate_lineage matches active_lineage; cross-lineage handover not needed")
        expected_ticket = sha(stable([
            HANDOVER_CONTEXT,
            persona_id,
            cabin["active_lineage"],
            candidate_lineage,
            cabin.get("head_commit"),
            cabin["self_core_file_sha256"],
            cabin["owner_wishes_file_sha256"],
        ]))
        if ticket != expected_ticket:
            raise Stale("persona cabin changed since audition was prepared; regenerate audition preview")
        _screen_for_level({"owner_note": owner_note}, cabin["level"])

        if decision == "adopt":
            old_lineage = cabin["active_lineage"]
            cabin["active_lineage"] = candidate_lineage
            cabin["carrier_model"] = candidate_model or candidate_lineage
            cabin["updated_at"] = day
            note_val = owner_note.strip() or f"人类试续写终审通过，由 {old_lineage} 跨谱系接棒"
            cabin["carrier_log"].append({
                "at": day,
                "event": "owner_approved_adopt",
                "lineage": candidate_lineage,
                "carrier_model": cabin["carrier_model"],
                "note": note_val,
            })
            saved = _persist_cabin_unlocked(
                cdir,
                cabin,
                commit_message=f"Owner-approved cross-lineage handover adopt for {persona_id}",
                frontier=frontier,
                event_record={
                    "kind": "handover_adopt",
                    "at": day,
                    "data": {
                        "previous_lineage": old_lineage,
                        "lineage": candidate_lineage,
                        "carrier_model": cabin["carrier_model"],
                        "note": note_val,
                    },
                },
            )
            return {
                "status": "adopted",
                "persona_id": persona_id,
                "previous_lineage": old_lineage,
                "active_lineage": saved["active_lineage"],
                "carrier_model": saved["carrier_model"],
                "head_commit": saved["head_commit"],
            }

        # decision == "newborn": prepare & commit zero-history newborn cabin FIRST,
        # then seal old cabin dormant so a failure creating the newborn leaves old cabin intact.
        require(type(new_persona_id) is str and ids(new_persona_id) and new_persona_id != persona_id,
                "newborn verdict requires a distinct valid new_persona_id")
        _check_new_cabin_id(new_persona_id)
        new_cdir = _cabin_dir(personas_dir, new_persona_id)
        require(not new_cdir.exists(), f"new_persona_id already exists: {new_persona_id}")

        newborn_wishes = cabin["owner_wishes"] if carry_owner_wishes else ""
        newborn_note = f"前任 {persona_id} 原地休眠封存，零历史新生初始化（未导入任何前任第一人称对话）"
        newborn_cabin = _build_initial_cabin_dict(
            new_persona_id,
            level=cabin["level"],
            origin_mode="newborn",
            predecessor_dormant_id=persona_id,
            lineage=candidate_lineage,
            carrier_model=candidate_model,
            stamp=day,
            budget_cfg=cabin["budgets"],
            owner_wishes=newborn_wishes,
            note=newborn_note,
            init_event="newborn_init",
        )
        # Check both exact events before creating or committing the new
        # cabin. Any determinate refusal of the old seal must be zero-write.
        seal_note = owner_note.strip() or f"跨谱系切换至 {candidate_lineage} 未强行扮演，原地封存休眠，新生舱为 {new_persona_id}"
        seal_event = _prepare_cabin_event(cdir, cabin, {
            "kind": "seal_dormant",
            "at": day,
            "data": {"newborn_persona_id": new_persona_id, "note": seal_note},
        }, frontier=frontier)
        newborn_event = _prepare_cabin_event(new_cdir, newborn_cabin, {
            "kind": "newborn_init",
            "at": day,
            "data": {
                "level": cabin["level"],
                "origin_mode": "newborn",
                "predecessor_dormant_id": persona_id,
                "lineage": candidate_lineage,
                "carrier_model": candidate_model or candidate_lineage,
                "budgets": dict(cabin["budgets"]),
                "owner_wishes": newborn_wishes.strip(),
                "note": newborn_note,
            },
        }, init_git=True)
        # Validate and prepare the exact replacement policy before either
        # cabin is materialized. An explicit no-rebind does not read policy.
        rebound_policy = None
        if rebind_policy and (personas_dir / "policy.json").exists():
            cfg = _read_policy_unlocked(personas_dir)
            changed = False
            if cfg["global_persona"] == persona_id:
                cfg["global_persona"] = new_persona_id
                changed = True
            for sc, bound_id in list(cfg["scope_bindings"].items()):
                if bound_id == persona_id:
                    cfg["scope_bindings"][sc] = new_persona_id
                    changed = True
            if changed:
                require(screen(cfg) == "public", "do not store secrets or restricted identifiers in persona policy")
                rebound_policy = cfg
        # A missing archive is reconstructible; a present non-directory is
        # a determinate conflict and must not leave a new cabin behind.
        archive = cdir / "archive"
        try:
            archive_type = archive.lstat().st_mode
        except FileNotFoundError:
            pass
        else:
            require(stat.S_ISDIR(archive_type), "persona archive must be a directory")
        new_cdir.mkdir(mode=0o700)
        try:
            born = _persist_cabin_unlocked(
                new_cdir,
                newborn_cabin,
                commit_message=f"Initialize zero-history newborn persona cabin {new_persona_id}",
                prepared_event=newborn_event,
                init_git=True,
            )
            cabin["lifecycle"] = "dormant"
            cabin["updated_at"] = day
            cabin["carrier_log"].append({
                "at": day,
                "event": "sealed_dormant_on_newborn",
                "lineage": cabin["active_lineage"],
                "carrier_model": cabin["carrier_model"],
                "note": seal_note,
            })
            sealed = _persist_cabin_unlocked(
                cdir,
                cabin,
                commit_message=f"Seal persona cabin {persona_id} dormant; spawn zero-history newborn {new_persona_id}",
                prepared_event=seal_event,
            )
            policy_rebound = rebound_policy is not None
            if policy_rebound:
                _atomic_json(personas_dir / "policy.json", rebound_policy)
        except Exception:
            # Either commit or the policy publication may already have happened.
            # Keep both cabins and their originals for read-only reconciliation;
            # a failed acknowledgement is not a rollback or permission to retry.
            raise Invalid(_PUBLICATION_UNKNOWN) from None

        return {
            "status": "newborn_created",
            "dormant_persona_id": persona_id,
            "dormant_head_commit": sealed["head_commit"],
            "newborn_persona_id": new_persona_id,
            "newborn_lineage": born["active_lineage"],
            "newborn_episodes_total": len(born["episodes"]),
            "newborn_head_commit": born["head_commit"],
            "policy_rebound": policy_rebound,
        }


def wake_cabin(
    home: Path | str,
    persona_id: str,
    *,
    lineage: str,
    carrier_model: str | None = None,
    note: str = "",
    at: str | None = None,
) -> dict:
    """Wake a previously dormant cabin when returning to its original bound lineage."""
    require(type(lineage) is str and ids(lineage), "invalid lineage")
    require(carrier_model is None or (type(carrier_model) is str and ids(carrier_model)),
            "invalid carrier_model")
    require(type(note) is str and len(note) <= 500, "note exceeds 500 chars")
    stamp = _utc_second() if at is None else at
    require(effective_time(stamp), "invalid timestamp")
    _parse_cutoff_dt(stamp, end_of_day=False)

    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        cdir, cabin, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        frontier = _ordinary_frontier(cdir, cabin)
        require(cabin["lifecycle"] == "dormant", "persona cabin is already active")
        require(lineage == cabin["active_lineage"],
                "dormant cabin can only wake directly on its bound lineage")
        _screen_for_level({"note": note}, cabin["level"])
        cabin["lifecycle"] = "active"
        if carrier_model:
            cabin["carrier_model"] = carrier_model
        cabin["updated_at"] = stamp
        wake_note = note.strip() or "切回原绑定谱系唤醒休眠个体舱"
        cabin["carrier_log"].append({
            "at": stamp,
            "event": "wake",
            "lineage": lineage,
            "carrier_model": cabin["carrier_model"],
            "note": wake_note,
        })
        saved = _persist_cabin_unlocked(
            cdir,
            cabin,
            commit_message=f"Wake dormant persona cabin {persona_id}",
            frontier=frontier,
            event_record={
                "kind": "wake",
                "at": stamp,
                "data": {
                    "lineage": lineage,
                    "carrier_model": cabin["carrier_model"],
                    "note": wake_note,
                },
            },
        )
        return {
            "status": "woken",
            "persona_id": persona_id,
            "lifecycle": saved["lifecycle"],
            "active_lineage": saved["active_lineage"],
            "carrier_model": saved["carrier_model"],
            "head_commit": saved["head_commit"],
        }


def _project_persona_events(persona_id: str, events: dict[str, dict]) -> tuple[dict, list[str]]:
    """Fold verified originals in causal order. This step has no filesystem effects."""
    ordered, tips = _persona_event_order(events)
    init_ev = events[ordered[0]]
    idata = init_ev["data"]
    level = idata["level"]
    require(level in ORDER, "invalid cabin classification level in init event")
    budget_cfg = _validate_budgets(idata.get("budgets"))
    cabin = _build_initial_cabin_dict(
        persona_id,
        level=level,
        origin_mode=idata["origin_mode"],
        predecessor_dormant_id=idata.get("predecessor_dormant_id"),
        lineage=idata["lineage"],
        carrier_model=idata.get("carrier_model"),
        stamp=init_ev["at"],
        budget_cfg=budget_cfg,
        owner_wishes=idata.get("owner_wishes", ""),
        note=idata.get("note", ""),
        init_event=init_ev["kind"],
    )
    _screen_for_level(init_ev, level)

    episodes_by_id: dict[str, dict] = {}
    for digest in ordered[1:]:
        ev = events[digest]
        _screen_for_level(ev, level)
        kind, at, data = ev["kind"], ev["at"], ev["data"]
        _require_not_before_birth(cabin, at)
        expected_lifecycle = "dormant" if kind == "wake" else "active"
        require(cabin["lifecycle"] == expected_lifecycle,
                "persona event lifecycle mismatch during reconcile")
        cabin["updated_at"] = at
        if kind == "wishes":
            w = data.get("owner_wishes", "")
            require(type(w) is str and len(w) <= 8192, "invalid owner_wishes in event")
            cabin["owner_wishes"] = w.strip()
        elif kind == "record":
            sid = data["session_id"]
            dev_id = data.get("device_id")
            harness = data.get("harness")
            require(type(sid) is str and ids(sid), "invalid session_id in record event")
            require(dev_id is None or (type(dev_id) is str and ids(dev_id)), "invalid device_id in event")
            require(harness is None or (type(harness) is str and ids(harness)), "invalid harness in event")
            cmodel = data.get("carrier_model")
            if cmodel is not None:
                require(type(cmodel) is str and ids(cmodel), "invalid carrier_model in event")
                if cmodel != cabin["carrier_model"]:
                    cabin["carrier_model"] = cmodel
                    cabin["carrier_log"].append({
                        "at": at,
                        "event": "same_lineage_carrier_shift",
                        "lineage": cabin["active_lineage"],
                        "carrier_model": cmodel,
                        "note": "同谱系载体型号平滑切换",
                    })
            if "episode" in data and data["episode"] is not None:
                ep = dict(data["episode"])
                eid = ep["episode_id"]
                require(type(eid) is str and ids(eid), "invalid episode_id in event")
                require(ep.get("recorded_at") == at and ep.get("session_id") == sid,
                        "persona episode time or session differs from event")
                _require_not_before_birth(cabin, ep["recorded_at"])
                comparable = {k: v for k, v in ep.items() if k != "seq"}
                if eid in episodes_by_id:
                    require(episodes_by_id[eid] == comparable,
                            "conflicting persona episode content across devices")
                else:
                    episodes_by_id[eid] = comparable
            if "fluid" in data and data["fluid"] is not None:
                for f_item in data["fluid"]:
                    _stage_fluid_entry(
                        cabin, f_item, default_session=sid, default_at=at, default_device_id=dev_id,
                    )
        elif kind == "reflect":
            require(data.get("lineage") == cabin["active_lineage"],
                    "reflect event lineage mismatch during reconcile")
            _apply_reflection_state(cabin, data, at)
        elif kind == "handover_adopt":
            new_lin = data["lineage"]
            require(type(new_lin) is str and ids(new_lin), "invalid lineage in handover_adopt")
            require(new_lin != cabin["active_lineage"],
                    "persona handover lineage mismatch during reconcile")
            cabin["active_lineage"] = new_lin
            cabin["carrier_model"] = data.get("carrier_model") or new_lin
            cabin["carrier_log"].append({
                "at": at,
                "event": "owner_approved_adopt",
                "lineage": new_lin,
                "carrier_model": cabin["carrier_model"],
                "note": data.get("note", ""),
            })
        elif kind == "seal_dormant":
            cabin["lifecycle"] = "dormant"
            cabin["carrier_log"].append({
                "at": at,
                "event": "sealed_dormant_on_newborn",
                "lineage": cabin["active_lineage"],
                "carrier_model": cabin["carrier_model"],
                "note": data.get("note", ""),
            })
        elif kind == "wake":
            require(data.get("lineage") == cabin["active_lineage"], "wake lineage mismatch")
            cabin["lifecycle"] = "active"
            if data.get("carrier_model"):
                cabin["carrier_model"] = data["carrier_model"]
            cabin["carrier_log"].append({
                "at": at,
                "event": "wake",
                "lineage": cabin["active_lineage"],
                "carrier_model": cabin["carrier_model"],
                "note": data.get("note", ""),
            })

    # Insertion order is the first occurrence of each episode in the
    # validated causal traversal. Re-sorting by time or episode_id would
    # change the tie-break for active anchors after an ordinary rebuild.
    cabin["episodes"] = [{**ep, "seq": idx}
                         for idx, ep in enumerate(episodes_by_id.values(), 1)]
    return cabin, tips


def reconcile_cabin(home: Path | str, persona_id: str) -> dict:
    """Deterministically merge and rebuild a persona cabin from its append-only ``events/`` stream.

    Supports conflict-free convergence after offline multi-device avatar writes
    (merging distinct episodes, cross-device fluid session echoes, wishes,
    reflections and carrier shifts) without relying on a central sequence counter.
    """
    personas_dir = _personas_root(home, create=False)
    with _locked(personas_dir):
        # Rebuild views only from an intact cabin. A user's draft is not an
        # event and must never be silently overwritten or swept into a commit.
        cdir, original, _ = _load_cabin_unlocked(personas_dir, persona_id, require_intact=True)
        head = original["head_commit"]
        require(not _git_cabin(cdir, "diff", "--cached", "--no-renames", "--name-only",
                               "-z", head, "--", "owner_wishes.md", "self_core.md"),
                "uncommitted persona draft; use persona wishes or restore-core")
        events_dir = cdir / "events"
        require(events_dir.exists() and not events_dir.is_symlink() and events_dir.is_dir(),
                "persona cabin has no events/ directory to reconcile")

        committed_events = _tracked_cabin_files(cdir, head, "events", ".json")
        committed_archives = _tracked_cabin_files(cdir, head, "archive", ".md")
        events: dict[str, dict] = {}
        remaining_committed = set(committed_events)
        extra_staged = []
        for entry in sorted(events_dir.glob("*.json")):
            raw = _read_event_bytes(entry)
            rel = "events/" + entry.name
            ev_hash, ev = _decode_cabin_event(raw, persona_id, rel)
            if rel in committed_events:
                require(_matches_git_blob(raw, committed_events[rel]),
                        "persona event differs from committed version")
                remaining_committed.remove(rel)
            else:
                extra_staged.append(rel)
            require(ev_hash not in events, "duplicate persona event")
            events[ev_hash] = ev

        require(not remaining_committed, "committed persona event is missing")
        cabin, _ = _project_persona_events(persona_id, events)
        archive_writes = []
        for ep in cabin["episodes"]:
            ep_rel = _episode_archive_rel(ep)
            ep_bytes = _format_episode_md(ep)
            ep_path = cdir / ep_rel
            changed = not ep_path.is_file() or ep_path.read_bytes() != ep_bytes
            if changed:
                archive_writes.append((ep_path, ep_bytes))
            # A descriptor already copied byte-for-byte in an offline merge
            # still needs publication if those bytes are absent from HEAD.
            if (changed or ep_rel not in committed_archives
                    or not _matches_git_blob(ep_bytes, committed_archives[ep_rel])):
                extra_staged.append(ep_rel)

        # Do not include a caller's stale staged inputs or unrelated edits in
        # this publication. Ordinary staged new events/archives are included
        # only when the verified working bytes will be staged below.
        staged = _git_cabin(cdir, "diff", "--cached", "--no-renames", "--name-only", "-z", head)
        allowed = {path.encode("ascii") for path in (*_CABIN_VIEW_FILES, *extra_staged)}
        require(all(path in allowed for path in staged.split(b"\x00") if path),
                "unexpected staged persona changes")
        require(_read_git_head(cdir) == head, "persona HEAD changed during reconcile")
        _ensure_private_dir(cdir / "archive", "persona archive")
        for ep_path, ep_bytes in archive_writes:
            _atomic_bytes(ep_path, ep_bytes)

        saved = _persist_cabin_unlocked(
            cdir,
            cabin,
            commit_message=f"Reconcile persona cabin {persona_id} from {len(events)} events",
            extra_staged=extra_staged,
            skip_empty_commit=True,
        )
        return {
            "status": "reconciled",
            "persona_id": persona_id,
            "events_replayed": len(events),
            "episodes_total": len(saved["episodes"]),
            "recent_fluid_total": len(saved["recent_fluid"]),
            "head_commit": saved["head_commit"],
        }


def register_cli(subparsers):
    """Register ``memorystrata persona ...`` top-level CLI subcommands (13 verbs)."""
    p = subparsers.add_parser("persona", help="manage pluggable 1+N individual consciousness cabins")
    actions = p.add_subparsers(dest="persona_verb", required=True)

    init = actions.add_parser("init", help="initialize a white-box Markdown/Git persona cabin")
    init.add_argument("--home", type=Path, required=True)
    init.add_argument("--id", dest="persona_id", required=True)
    init.add_argument("--lineage", required=True)
    init.add_argument("--model")
    init.add_argument("--level", choices=ORDER, default="private")
    init.add_argument("--wishes-file", type=Path)
    init.add_argument("--at")

    status = actions.add_parser("status", help="inspect persona mounting policy and cabin integrity")
    status.add_argument("--home", type=Path, required=True)
    status.add_argument("--id", dest="persona_id")

    pol = actions.add_parser("policy", help="view or configure off | scoped | global mounting policy")
    pol.add_argument("--home", type=Path, required=True)
    pol.add_argument("--mode", choices=MODES)
    pol.add_argument("--global-persona")
    pol.add_argument("--clear-global", action="store_true")
    pol.add_argument("--bind", action="append", default=[], metavar="SCOPE=PERSONA")
    pol.add_argument("--unbind", action="append", default=[], metavar="SCOPE")
    pol.add_argument("--mute", action="append", default=[], metavar="SCOPE")
    pol.add_argument("--unmute", action="append", default=[], metavar="SCOPE")

    res = actions.add_parser("resolve", help="resolve effective mounted persona for a scope")
    res.add_argument("--home", type=Path, required=True)
    res.add_argument("--scope")
    res.add_argument("--lineage")
    res.add_argument("--max-level", choices=ORDER)

    wishes = actions.add_parser("wishes", help="update external read-only owner_wishes.md")
    wishes.add_argument("--home", type=Path, required=True)
    wishes.add_argument("--id", dest="persona_id", required=True)
    wishes.add_argument("--from", dest="input", type=Path, required=True)
    wishes.add_argument("--at")

    rec = actions.add_parser("record", help="record a verbatim episodic anchor and/or fluid leaning")
    rec.add_argument("--home", type=Path, required=True)
    rec.add_argument("--id", dest="persona_id", required=True)
    rec.add_argument("--from", dest="input", type=Path, required=True)

    refl = actions.add_parser("reflect", help="build Reflect guidance package or apply consolidated self_core")
    refl.add_argument("--home", type=Path, required=True)
    refl.add_argument("--id", dest="persona_id", required=True)
    refl.add_argument("--day", required=True)
    refl.add_argument("--apply", type=Path)

    ren = actions.add_parser("render", help="render dual-block [Workspace Rules] ⊥ [Persona Cabin] context")
    ren.add_argument("--home", type=Path, required=True)
    ren.add_argument("--day", required=True)
    target = ren.add_mutually_exclusive_group(required=True)
    target.add_argument("--id", dest="persona_id")
    target.add_argument("--scope")
    ren.add_argument("--lineage")
    ren.add_argument("--max-level", choices=ORDER)
    ren.add_argument("--taint", choices=ORDER, default="public")
    ren.add_argument("--read-level", action="append", choices=ORDER, default=[])
    ren.add_argument("--workspace-rules-file", type=Path)

    exp = actions.add_parser("export-fact", help="export attributed 3rd-person Layer-3 capture payload")
    exp.add_argument("--home", type=Path, required=True)
    exp.add_argument("--id", dest="persona_id", required=True)
    exp.add_argument("--from", dest="input", type=Path, required=True)

    ho = actions.add_parser("handover", help="prepare cross-lineage human audition or execute adopt/newborn")
    ho.add_argument("--home", type=Path, required=True)
    ho.add_argument("--id", dest="persona_id", required=True)
    ho.add_argument("--lineage", required=True)
    ho.add_argument("--model")
    ho.add_argument("--day", required=True)
    ho.add_argument("--decide", choices=("adopt", "newborn"))
    ho.add_argument("--ticket")
    ho.add_argument("--new-id")
    ho.add_argument("--note", default="")
    ho.add_argument("--carry-wishes", action="store_true")
    ho.add_argument("--no-rebind", action="store_true")

    wake = actions.add_parser("wake", help="wake a dormant persona cabin on its original bound lineage")
    wake.add_argument("--home", type=Path, required=True)
    wake.add_argument("--id", dest="persona_id", required=True)
    wake.add_argument("--lineage", required=True)
    wake.add_argument("--model")
    wake.add_argument("--note", default="")
    wake.add_argument("--at")

    restore = actions.add_parser("restore-core", help="restore self_core.md / owner_wishes.md from canonical digests")
    restore.add_argument("--home", type=Path, required=True)
    restore.add_argument("--id", dest="persona_id", required=True)

    reconcile = actions.add_parser("reconcile", help="deterministically merge and rebuild cabin views from events/")
    reconcile.add_argument("--home", type=Path, required=True)
    reconcile.add_argument("--id", dest="persona_id", required=True)


def _read_bounded_utf8(path: Path, limit: int = 1024 * 1024) -> str:
    _no_symlink(path, "CLI input file")
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    require(len(raw) <= limit, "persona input exceeds 1 MiB limit")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Invalid("persona input must be valid UTF-8") from exc


def run_cli(args: argparse.Namespace) -> dict:
    verb = args.persona_verb
    if verb == "init":
        wishes = _read_bounded_utf8(args.wishes_file, 65536) if args.wishes_file else ""
        return create_cabin(
            args.home,
            args.persona_id,
            lineage=args.lineage,
            carrier_model=args.model,
            level=args.level,
            owner_wishes=wishes,
            at=args.at,
        )
    if verb == "status":
        return inspect_cabin(args.home, args.persona_id)
    if verb == "policy":
        has_mutation = bool(
            args.mode is not None
            or args.global_persona is not None
            or args.clear_global
            or args.bind
            or args.unbind
            or args.mute
            or args.unmute
        )
        if not has_mutation:
            return get_policy(args.home)
        require(not (args.global_persona is not None and args.clear_global),
                "cannot combine --global-persona and --clear-global")
        binds = {}
        for pair in args.bind:
            require("=" in pair, "--bind expects SCOPE=PERSONA_ID")
            sc, pid = pair.split("=", 1)
            binds[sc] = pid
        gp = None if args.clear_global else (args.global_persona if args.global_persona is not None else ...)
        return configure_policy(
            args.home,
            mode=args.mode,
            global_persona=gp,
            bind_scopes=binds or None,
            unbind_scopes=args.unbind or None,
            mute_scopes=args.mute or None,
            unmute_scopes=args.unmute or None,
        )
    if verb == "resolve":
        return resolve_persona(
            args.home,
            scope=args.scope,
            candidate_lineage=args.lineage,
            max_allowed_level=args.max_level,
        )
    if verb == "wishes":
        return set_owner_wishes(
            args.home,
            args.persona_id,
            _read_bounded_utf8(args.input, 65536),
            at=args.at,
        )
    if verb == "record":
        payload = parse(_read_bounded_utf8(args.input).encode("utf-8"))
        return record_interaction(args.home, args.persona_id, payload)
    if verb == "reflect":
        if args.apply is None:
            return build_reflect_package(args.home, args.persona_id, day=args.day)
        payload = parse(_read_bounded_utf8(args.apply).encode("utf-8"))
        return apply_reflection(args.home, args.persona_id, payload, day=args.day)
    if verb == "render":
        rules = _read_bounded_utf8(args.workspace_rules_file, 262144) if args.workspace_rules_file else ""
        return render_dual_block_context(
            args.home,
            day=args.day,
            persona_id=args.persona_id,
            scope=args.scope,
            candidate_lineage=args.lineage,
            max_allowed_level=args.max_level,
            current_taint=args.taint,
            read_slice_levels=args.read_level,
            workspace_rules_text=rules,
        )
    if verb == "export-fact":
        payload = parse(_read_bounded_utf8(args.input).encode("utf-8"))
        return export_objective_experience(args.home, args.persona_id, payload)
    if verb == "handover":
        if args.decide is None:
            require(args.ticket is None and args.new_id is None,
                    "--ticket and --new-id require --decide")
            return prepare_handover_audition(
                args.home,
                args.persona_id,
                candidate_lineage=args.lineage,
                candidate_model=args.model,
                day=args.day,
            )
        require(args.ticket is not None, "--decide requires --ticket from audition preview")
        return resolve_handover(
            args.home,
            args.persona_id,
            ticket=args.ticket,
            decision=args.decide,
            candidate_lineage=args.lineage,
            candidate_model=args.model,
            new_persona_id=args.new_id,
            owner_note=args.note,
            carry_owner_wishes=args.carry_wishes,
            rebind_policy=not args.no_rebind,
            day=args.day,
        )
    if verb == "wake":
        return wake_cabin(
            args.home,
            args.persona_id,
            lineage=args.lineage,
            carrier_model=args.model,
            note=args.note,
            at=args.at,
        )
    if verb == "restore-core":
        return restore_untampered_core(args.home, args.persona_id)
    if verb == "reconcile":
        return reconcile_cabin(args.home, args.persona_id)
    raise Invalid("unknown persona subcommand")
