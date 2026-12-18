"""Optional Linux OS control test; never run against user paths.

Constrain this one synthetic child further, not the host. A Landlock test on
one kernel is not attestation of arbitrary desktop clients or network policy.
"""
import json
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory


def client():
    import ctypes
    import os
    path = sys.stdin.readline().strip()
    libc = ctypes.CDLL(None, use_errno=True)
    # Linux UAPI on x86-64 and arm64. Deny future read opens and directory
    # enumeration in the child, leaving only pre-established channel input.
    access = ctypes.c_uint64((1 << 2) | (1 << 3))
    fd = libc.syscall(444, ctypes.byref(access), ctypes.sizeof(access), 0)
    if fd < 0 or libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, fd, 0):
        print("unavailable", flush=True)
        return
    os.close(fd)
    def raw_denied():
        try:
            with open(path, "rb"):
                raise RuntimeError("unexpected raw access")
        except PermissionError:
            pass

    for phase in ("initial", "granted", "revoked"):
        raw_denied()
        print(phase, flush=True)
        result = json.loads(sys.stdin.readline())
        if phase == "initial":
            assert_exact(result, {"status": "permission_required", "required_level": "sensitive"})
        elif phase == "granted":
            assert_exact(result, {"status": "ready", "value": "confirmed protected fixture"})
        else:
            assert_exact(result, {"status": "denied"})
    raw_denied()
    print("passed", flush=True)


def assert_exact(got, expected):
    if got != expected:
        raise RuntimeError("unexpected broker response")


def checked_fact(journal, key, day, value):
    fragment = f"From {day}: {value}."
    inputs = (
        ("receive", "capture", {"origin": "fixture", "edition": "v1", "text": fragment, "targets": ["key"]}),
        ("process", "assess", {"receipt": f"{key}-receive", "outcome": "ok", "claims": [
            {"id": key, "anchor": "key", "when": day, "grade": "reported", "value": value, "fragment": fragment}]}),
        ("decide", "review", {"actor": "owner", "anchor": "key", "when": day, "reviewed": [key],
                              "choose": key, "reason": "synthetic owner check"}),
    )
    journal.commit([{"id": f"{key}-{ident}", "op": op, "scope": "demo", "at": "2030-01-03T00:00:00Z",
                     "data": data} for ident, op, data in inputs])


def authorized_steps(gate, session):
    """Authorization commands belong to the trusted parent, never the child."""
    query = (session, "demo", "key", "2030-01-03")
    yield "initial", gate.read(*query)
    gate.authorize(session, "demo", "sensitive", allow=True)
    selected = gate.read(*query)
    pin = selected.get("pin")
    if not pin or gate.recheck(session, pin, "2030-01-03") != {"status": "ready"} \
            or session.taint != "sensitive":
        raise RuntimeError("granted fact lacked a current scoped proof")
    yield "granted", {k: selected[k] for k in ("status", "value")}
    gate.authorize(session, "demo", "sensitive", allow=False)
    if gate.recheck(session, pin, "2030-01-03") != {"status": "denied"} or session.taint != "sensitive":
        raise RuntimeError("revoked proof reused or delivered taint cleared prematurely")
    yield "revoked", gate.read(*query)


def run():
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"):
        return "unavailable"
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from memorystrata.access import Broker, Profile
    from memorystrata.journal import Journal
    with TemporaryDirectory() as tmp:
        paths = {k: Path(tmp) / (k+".git") for k in ("private", "sensitive")}
        checked_fact(Journal.create(paths["private"]), "old", "2030-01-01", "previous fixture")
        checked_fact(Journal.create(paths["sensitive"], "sensitive"), "current", "2030-01-02",
                     "confirmed protected fixture")
        gate = Broker(paths, {"demo": "private"}, policy="one", admitted=True)
        session = gate.issue(Profile("tester", "client", "test", ("demo",), clearance="sensitive",
                                     model_limit="sensitive", environment_limit="sensitive"))
        marker = paths["sensitive"] / "HEAD"
        if not marker.read_bytes():
            raise RuntimeError("missing synthetic control")
        with subprocess.Popen([sys.executable, "-B", "-I", __file__, "--child"], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            print(marker, file=child.stdin, flush=True)
            response = child.stdout.readline().strip()
            if response == "unavailable":
                return response
            steps = authorized_steps(gate, session)
            for expected in ("initial", "granted", "revoked"):
                phase, data = next(steps)
                if response != expected or phase != expected:
                    raise RuntimeError("direct-access check failed")
                print(json.dumps(data), file=child.stdin, flush=True)
                if expected != "revoked":
                    response = child.stdout.readline().strip()
            if child.stdout.readline().strip() != "passed" or child.wait(timeout=10):
                raise RuntimeError("broker test failed")
        return "passed"


if __name__ == "__main__":
    if sys.argv[1:] == ["--child"]:
        client()
    else:
        print(json.dumps({"synthetic_linux_child": run()}))
