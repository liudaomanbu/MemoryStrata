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
    try:
        with open(path, "rb"):
            raise RuntimeError("unexpected raw access")
    except PermissionError:
        print("raw denied", flush=True)
    print("query", flush=True)
    result = json.loads(sys.stdin.readline())
    if result != {"status": "permission_required", "required_level": "sensitive"}:
        raise RuntimeError("unexpected broker response")
    print("passed", flush=True)


def run():
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"):
        return "unavailable"
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from memorystrata.access import Broker, Profile
    from memorystrata.journal import Journal
    with TemporaryDirectory() as tmp:
        paths = {k: Path(tmp) / (k+".git") for k in ("private", "sensitive")}
        Journal.create(paths["private"])
        restricted = Journal.create(paths["sensitive"], "sensitive")
        restricted.commit([{"id": "notice", "at": "2030-01-01T00:00:00Z", "op": "capture",
                            "scope": "demo", "data": {"text": "synthetic canary only",
                            "targets": ["key"], "origin": "local", "edition": "v1"}}])
        gate = Broker(paths, {"demo": "private"}, policy="one", admitted=False)
        session = gate.issue(Profile("tester", "client", "test", ("demo",)))
        marker = paths["sensitive"] / "HEAD"
        if not marker.read_bytes():
            raise RuntimeError("missing synthetic control")
        with subprocess.Popen([sys.executable, "-B", "-I", __file__, "--child"], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            print(marker, file=child.stdin, flush=True)
            response = child.stdout.readline().strip()
            if response == "unavailable":
                return response
            if response != "raw denied" or child.stdout.readline().strip() != "query":
                raise RuntimeError("direct-access check failed")
            data = gate.read(session, "demo", "key", "2030-01-01")
            print(json.dumps(data), file=child.stdin, flush=True)
            if child.stdout.readline().strip() != "passed" or child.wait(timeout=10):
                raise RuntimeError("broker test failed")
        return "passed"


if __name__ == "__main__":
    if sys.argv[1:] == ["--child"]:
        client()
    else:
        print(json.dumps({"synthetic_linux_child": run()}))
