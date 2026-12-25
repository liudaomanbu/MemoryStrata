"""Real local kernel, synthetic transport only. No external services or ledger."""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
import queue
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import memorystrata
from memorystrata import local_ipc as ipc


def stop_never():
    return False


class CompletionState(unittest.TestCase):
    """Pure status decisions, not actual Win32 cancellation evidence."""
    def test_only_success_or_known_terminal_windows_status_verifies_completion(self):
        self.assertTrue(ipc._win_completion_verified(True, 0))
        for code in (38, 109, 232, 233, 995):
            self.assertTrue(ipc._win_completion_verified(False, code))
        for code in (0, 6, 87, 996, 997, 1168):  # API failure, incomplete, pending, not found
            self.assertFalse(ipc._win_completion_verified(False, code))


    def test_disconnect_requires_success_or_explicit_absent_peer(self):
        self.assertTrue(ipc._win_disconnect_verified(True, 0))
        self.assertTrue(ipc._win_disconnect_verified(False, 233))
        for code in (0, 6, 87, 109, 232, 995, 996, 997, 1168):
            self.assertFalse(ipc._win_disconnect_verified(False, code))


class Frames(unittest.TestCase):
    def test_encoding_and_strict_bounded_frame_reader(self):
        class Fake:
            def __init__(self, data):
                self.data = data
                self.total = 0

            def read(self, count, _deadline, _cancelled):
                result, self.data = self.data[:count], self.data[count:]
                self.total += len(result)
                return result

        for bad in (b'{"a":1,"A":2}\n', b'{"x":NaN}\n', b'[]\n', b'{"x":"\xff"}\n'):
            stream = ipc._Frames(Fake(bad), stop_never, limit=64)
            with self.assertRaisesRegex(ipc.IPCError, "bad_frame"):
                stream.read(time.monotonic() + 1)
        raw = Fake(b"x" * 100000)
        stream = ipc._Frames(raw, stop_never, limit=64)
        with self.assertRaisesRegex(ipc.IPCError, "frame_too_large"):
            stream.read(time.monotonic() + 1)
        self.assertEqual(raw.total, 65)
        self.assertEqual(len(stream.buffer), 65)
        good = ipc._Frames(Fake(ipc._encode({"note": "合成"}) + b'{"next":true}\n'), stop_never)
        self.assertEqual(good.read(time.monotonic() + 1), {"note": "合成"})
        self.assertEqual(good.read(time.monotonic() + 1), {"next": True})
        with self.assertRaisesRegex(ipc.IPCError, "frame_too_large"):
            ipc._encode({"body": "x" * 1024}, 64)


@unittest.skipIf(os.name == "nt", "Unix filesystem and peer credentials")
class UnixEndpoint(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.root.chmod(0o700)
        self.endpoint = ipc.Endpoint("unix-fixture", self.root)

    def require_native(self):
        # Local explicit evidence-only flag. CI must run the real kernel
        # tests; a missing native primitive there is a failure by default.
        if (os.environ.get("MEMORYSTRATA_IPC_LOCAL_ENV_SKIP") != "1"
                or os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI")):
            return
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
                pass
        except PermissionError as exc:
            if exc.errno == errno.EPERM:
                self.skipTest("local execution environment forbids AF_UNIX (EPERM); not verified")
            raise

    def test_modes_uid_and_round_trip(self):
        self.require_native()
        server = ipc._UnixListener(self.endpoint, 8)
        self.addCleanup(server.close)
        n = Path(self.endpoint.name).lstat()
        self.assertTrue(stat.S_ISSOCK(n.st_mode))
        self.assertEqual((stat.S_IMODE(n.st_mode), n.st_uid), (0o600, os.getuid()))
        deadline = time.monotonic() + 4
        client = ipc._unix_connect(self.endpoint, deadline, stop_never)
        self.addCleanup(client.close)
        channel = server.accept(stop_never)
        self.addCleanup(channel.close)
        self.assertEqual(ipc._peer_uid(client.conn), os.getuid())
        self.assertEqual(ipc._peer_uid(channel.conn), os.getuid())
        client.write(b'{"unit":1}\n', deadline, stop_never)
        server_frames = ipc._Frames(channel, stop_never)
        self.assertEqual(server_frames.read(deadline), {"unit": 1})
        server_frames.write({"ok": True}, deadline)
        self.assertEqual(ipc._Frames(client, stop_never).read(deadline), {"ok": True})

    def test_wrong_directory_and_link_fail_without_changes(self):
        self.root.chmod(0o755)
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._UnixListener(self.endpoint, 8)
        self.assertFalse(Path(self.endpoint.name).exists())
        self.root.chmod(0o700)
        target = self.root / "target"
        target.mkdir(mode=0o700)
        link = self.root / "link"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._UnixListener(ipc.Endpoint("other", link), 8)
        self.assertEqual(list(target.iterdir()), [])

    def test_stale_socket_reclaimed_but_active_or_other_type_not(self):
        self.require_native()
        node = Path(self.endpoint.name)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(node))
            node.chmod(0o600)
        s = ipc._UnixListener(self.endpoint, 8)
        try:
            with self.assertRaisesRegex(ipc.IPCError, "endpoint_busy"):
                ipc._UnixListener(self.endpoint, 8)
            self.assertTrue(node.exists())
        finally:
            s.close()
        self.assertFalse(node.exists())
        node.write_text("fixture")
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._UnixListener(self.endpoint, 8)
        self.assertEqual(node.read_text(), "fixture")

    def test_peer_rejection_and_directory_or_mode_recheck(self):
        self.require_native()
        s = ipc._UnixListener(self.endpoint, 8)
        self.addCleanup(s.close)
        node = Path(self.endpoint.name)
        node.chmod(0o666)
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._unix_connect(self.endpoint, time.monotonic()+1, stop_never)
        node.chmod(0o600)
        with patch.object(ipc, "_peer_uid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(ipc.IPCError, "peer_denied"):
                ipc._unix_connect(self.endpoint, time.monotonic()+1, stop_never)


@unittest.skipUnless(os.name == "nt", "actual Windows native pipe")
class WindowsEndpoint(unittest.TestCase):
    def test_native_pool_acl_peer_and_first_instance(self):
        endpoint = ipc.Endpoint("win-" + ipc.secrets.token_hex(8))
        server = ipc._WinListener(endpoint, 8, 64)
        self.addCleanup(server.close)
        self.assertEqual(len(server.handles), 8)
        for h in server.handles:
            ipc._pipe_acl(h, ipc._own_sid())
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_busy"):
            ipc._WinListener(endpoint, 2, 64)
        deadline = time.monotonic() + 5
        client = ipc._win_connect(endpoint, deadline, stop_never)
        self.addCleanup(client.close)
        # Client connects to any available instance; listening workers race,
        # so round-trip is exercised via LocalServer in the protocol tests.
        ipc._pipe_acl(client.handle, ipc._own_sid())
        ipc._pipe_peer(client.handle, False, ipc._own_sid())



    def test_native_cancel_pending_read_and_verify_completion_before_reuse(self):
        # A newly paired local fixture sends no data until the first read is
        # known to have entered its pending wait. This is ordinary cancellation,
        # not a simulated Win32 result or a real host connection.
        endpoint = ipc.Endpoint("cancel-fixture-" + ipc.secrets.token_hex(8))
        listener = ipc._WinListener(endpoint, 1, 1)
        self.addCleanup(listener.close)
        client = ipc._win_connect(endpoint, time.monotonic()+5, stop_never)
        self.addCleanup(client.close)
        accept_deadline = time.monotonic()+5
        server = listener.accept(0, lambda: time.monotonic() >= accept_deadline)
        self.addCleanup(server.close)
        entered, cancel = threading.Event(), threading.Event()
        checks = 0
        def cancellation():
            nonlocal checks
            checks += 1
            if checks >= 2:  # slot check first, then the pending-operation wait
                entered.set()
            return cancel.is_set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(server.read, 8, time.monotonic()+5, cancellation)
            try:
                self.assertTrue(entered.wait(2))
            finally:
                cancel.set()
            with self.assertRaisesRegex(ipc.IPCError, "cancelled"):
                pending.result(timeout=5)
        self.assertTrue(ipc._native_shutdown_verified())
        payload = b"ordinary"
        deadline = time.monotonic()+3
        client.write(payload, deadline, stop_never)
        result = bytearray()
        while len(result) < len(payload):
            part = server.read(len(payload)-len(result), deadline, stop_never)
            self.assertTrue(part)
            result.extend(part)
        self.assertEqual(bytes(result), payload)

    def test_native_closed_peer_disconnect_then_reuse_same_instance(self):
        endpoint = ipc.Endpoint("recycle-fixture-" + ipc.secrets.token_hex(8))
        listener = ipc._WinListener(endpoint, 1, 1)
        pending = None
        deferred_cleanup = False

        def close_after_accept(future):
            # A failed connect may still leave an accepted server channel.
            # Only a completed future may release that channel or listener.
            try:
                if future is not None:
                    try:
                        accepted = future.result(timeout=0)
                    except ipc.IPCError as exc:
                        if exc.code != "cancelled":
                            raise
                    else:
                        accepted.close()
            finally:
                listener.close()

        def cleanup_listener():
            if not deferred_cleanup:
                self.assertTrue(pending is None or pending.done(),
                                "accept not finished; refuse listener close")
                close_after_accept(pending)

        self.addCleanup(cleanup_listener)
        original = listener.handles[0]
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            for _ in range(2):
                deadline = time.monotonic()+5
                cancel = threading.Event()
                # A disconnected instance must accept again before reuse.
                pending = pool.submit(listener.accept, 0,
                                      lambda: cancel.is_set() or time.monotonic() >= deadline)
                client = server = None
                try:
                    client = ipc._win_connect(endpoint, deadline, stop_never)
                    self.addCleanup(client.close)
                    server = pending.result(timeout=max(0, deadline-time.monotonic()))
                    self.addCleanup(server.close)
                    self.assertEqual(server.handle, original)
                    client.close()
                    self.assertEqual(server.read(8, deadline, stop_never), b"")
                    server.close()  # prior client closed; server still must disconnect
                finally:
                    cancel.set()
                    try:
                        if client is not None:
                            client.close()
                    finally:
                        if server is None:
                            # Cleanup only: allow the already bounded native
                            # cancellation confirmation (2 s) to finish. This
                            # does not extend the 5 s connection deadline.
                            try:
                                accepted = pending.result(timeout=3)
                            except ipc.IPCError as exc:
                                if exc.code != "cancelled":
                                    raise
                            else:
                                accepted.close()
                        else:
                            server.close()
        finally:
            if pending is not None and not pending.done():
                # The bounded wait failed; do not close an in-use native
                # handle or claim verified cleanup. The test still fails,
                # and ownership returns only after actual accept completion.
                deferred_cleanup = True
                pending.add_done_callback(close_after_accept)
            pool.shutdown(wait=not deferred_cleanup)
        listener.close()
        self.assertEqual(listener.handles, [])
        self.assertTrue(ipc._native_shutdown_verified())

    def test_native_client_will_not_accept_noncanonical_same_user_dacl(self):
        # Deliberately narrower same-SID permissions, no extra principal,
        # no real payload and no network. A PID/SID match alone is insufficient.
        endpoint = ipc.Endpoint("acl-fixture-" + ipc.secrets.token_hex(8))
        sid = ipc._own_sid()
        desc = ipc._P()
        self.assertTrue(ipc._sddl("D:P(A;;GRGW;;;" + sid + ")", 1, ipc._c.byref(desc), None))
        try:
            sa = ipc._SecurityAttributes(ipc._c.sizeof(ipc._SecurityAttributes), desc, False)
            handle = ipc._create_pipe(endpoint.name, 3 | ipc._OVERLAPPED_FLAG | ipc._FIRST_INSTANCE,
                                      ipc._REJECT_REMOTE, 1, 65536, 65536, 100, ipc._c.byref(sa))
            self.assertTrue(handle and handle != ipc._INVALID)
        finally:
            ipc._free_owned_memory(desc)
        self.addCleanup(ipc._close_owned_handle, handle)
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._pipe_acl(handle, sid)
        with self.assertRaisesRegex(ipc.IPCError, "endpoint_denied"):
            ipc._win_connect(endpoint, time.monotonic()+1, stop_never)


# These use the same protocol state machine over a bounded in-memory
# test channel, and are deliberately *not* labelled native IPC tests.
class _QueueChannel:
    def __init__(self, incoming, outgoing):
        self.incoming, self.outgoing = incoming, outgoing
        self.pending = b""
        self.closed = False

    def read(self, count, deadline, cancelled):
        while not self.pending:
            timeout = ipc._remaining(deadline, cancelled)
            try:
                self.pending = self.incoming.get(timeout=timeout)
            except queue.Empty:
                continue
            if self.pending is None:
                return b""
        result, self.pending = self.pending[:count], self.pending[count:]
        return result

    def write(self, data, deadline, cancelled):
        for offset in range(0, len(data), ipc.CHUNK):
            part = data[offset:offset+ipc.CHUNK]
            while True:
                try:
                    self.outgoing.put(part, timeout=ipc._remaining(deadline, cancelled))
                    break
                except queue.Full:
                    continue

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.outgoing.put(None, timeout=.1)
            except queue.Full:
                pass


def _pair():
    a, b = queue.Queue(16), queue.Queue(16)
    return _QueueChannel(a, b), _QueueChannel(b, a)


class ProtocolState(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.endpoint = ipc.Endpoint("state-fixture", self.root)
        self.key, self.digest = ipc.new_key(), "d" * 64
        self.calls = []

    def handler(self, body, context):
        self.calls.append((body, context.connection_id))
        return {"echo": body, "phase": "synthetic"}

    def channel(self, handler=None, frame_timeout=2):
        local, remote = _pair()
        interrupted = threading.Event()
        server = ipc.LocalServer(self.endpoint, self.key, self.digest, handler or self.handler,
                                 frame_timeout=frame_timeout)
        def serve():
            try:
                server._serve_channel(remote, "synthetic-connection", interrupted)
            finally:
                remote.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(remote.close)
        self.addCleanup(local.close)
        self.addCleanup(interrupted.set)
        return local, interrupted, thread

    def open(self, **kw):
        c, flag, t = self.channel(**kw)
        client_flag = threading.Event()
        frames = ipc._Frames(c, client_flag.is_set)
        ipc._client_auth(frames, self.endpoint, self.key, self.digest, 1, time.monotonic()+1)
        stream = ipc.LocalConnection(c, client_flag, frames, 1)
        self.addCleanup(stream.close)
        return stream, flag, t

    def test_multi_frames_and_no_raw_key_in_proof(self):
        stream, flag, _ = self.open()
        for i in range(4):
            self.assertEqual(stream.request({"n": i})["echo"], {"n": i})
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(flag.is_set())
        args = (1, self.endpoint.workspace, self.digest, "1"*64, "2"*64)
        c = ipc._proof(self.key, "client", *args)
        s = ipc._proof(self.key, "server", *args)
        self.assertNotEqual(c, s)
        self.assertEqual(len(c), 64)
        self.assertNotIn(self.key.hex(), c)

    def test_fixed_cross_language_proof_vector(self):
        values = (1, "synthetic", "d"*64, "1"*64, "2"*64)
        self.assertEqual(ipc._proof(bytes(range(32)), "client", *values),
                         "f04dfd6794923697b95e64d5e6854f4c82b6d0eecbf690c0285adedd9757186e")
        self.assertEqual(ipc._proof(bytes(range(32)), "server", *values),
                         "822b3c64de9840052f57c5b45f1caa1819965a08c590fb4dc0253ce266dad8b4")

    def test_invalid_hello_rejected_without_callback(self):
        for key, digest, version, code in ((ipc.new_key(), self.digest, 1, "denied"),
                                            (self.key, "e"*64, 1, "program_mismatch"),
                                            (self.key, self.digest, 2, "protocol_mismatch")):
            c, _, _ = self.channel()
            frames = ipc._Frames(c, stop_never)
            with self.assertRaisesRegex(ipc.IPCError, code):
                ipc._client_auth(frames, self.endpoint, key, digest, version, time.monotonic()+1)
            c.close()
        self.assertEqual(self.calls, [])

    def test_out_of_order_and_replayed_hello_are_denied(self):
        c, _, _ = self.channel()
        f = ipc._Frames(c, stop_never)
        deadline = time.monotonic()+1
        first = f.read(deadline)["server_challenge"]
        nonce = "a"*64
        context = (1, self.endpoint.workspace, self.digest, first, nonce)
        hello = {"type": "hello", "protocol_version": 1, "workspace_id": self.endpoint.workspace,
                 "program_digest": self.digest, "client_nonce": nonce,
                 "proof": ipc._proof(self.key, "client", *context)}
        f.write({"type": "request", "body": {"untrusted": True}}, deadline)
        self.assertEqual(f.read(deadline), {"type": "error", "code": "denied"})
        c.close()
        c2, _, _ = self.channel()
        f2 = ipc._Frames(c2, stop_never)
        self.assertNotEqual(first, f2.read(deadline)["server_challenge"])
        f2.write(hello, deadline)
        self.assertEqual(f2.read(deadline), {"type": "error", "code": "denied"})
        c2.close()
        self.assertEqual(self.calls, [])

    def test_client_checks_server_proof(self):
        c, s = _pair()
        self.addCleanup(c.close)
        self.addCleanup(s.close)
        def fake_server():
            f = ipc._Frames(s, stop_never)
            until = time.monotonic()+1
            f.write({"type": "challenge", "server_challenge": "a"*64}, until)
            hello = f.read(until)
            self.assertNotIn("key", hello)
            f.write({"type": "authenticated", "proof": "b"*64}, until)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(fake_server)
            with self.assertRaisesRegex(ipc.IPCError, "denied"):
                ipc._client_auth(ipc._Frames(c, stop_never), self.endpoint, self.key, self.digest, 1,
                                 time.monotonic()+1)
            result.result(timeout=2)

    def test_large_response_and_repeat_request_fail_closed(self):
        def large(body, context):
            self.calls.append(body)
            return {"data": "x" * ipc.MAX_REQUEST}
        stream, _, _ = self.open(handler=large)
        with self.assertRaisesRegex(ipc.IPCError, "response_too_large"):
            stream.request({"n": 1})
        with self.assertRaisesRegex(ipc.IPCError, "closed"):
            stream.request({"n": 2})
        self.assertEqual(self.calls, [{"n": 1}])

    def test_cancel_after_entry_never_returns_callback_result(self):
        entered = threading.Event()
        def cooperative(body, ctx):
            self.calls.append(body)
            entered.set()
            ctx.cancelled.wait(1)
            return {"must_not_return": True}
        stream, flag, worker = self.open(handler=cooperative)
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(stream.request, {"n": 1})
            self.assertTrue(entered.wait(1))
            flag.set()
            with self.assertRaises(ipc.IPCError):
                request.result(timeout=2)
        self.assertEqual(self.calls, [{"n": 1}])
        worker.join(1)
        self.assertFalse(worker.is_alive())

    def test_timeout_no_replay_or_second_callback(self):
        def slow(body, ctx):
            self.calls.append(body)
            time.sleep(.18)
            return {"late": True}
        stream, _, worker = self.open(handler=slow, frame_timeout=.5)
        with self.assertRaisesRegex(ipc.IPCError, "timeout"):
            stream.request({"n": 1}, timeout=.06)
        with self.assertRaisesRegex(ipc.IPCError, "closed"):
            stream.request({"n": 2})
        self.assertEqual(self.calls, [{"n": 1}])


def _native_endpoint(test):
    if (os.name != "nt" and os.environ.get("MEMORYSTRATA_IPC_LOCAL_ENV_SKIP") == "1"
            and not os.environ.get("GITHUB_ACTIONS") and not os.environ.get("CI")):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
                pass
        except PermissionError as exc:
            if exc.errno == errno.EPERM:
                test.skipTest("local execution environment forbids AF_UNIX (EPERM); not verified")
            raise
    root = Path(test.enterContext(TemporaryDirectory()))
    if os.name != "nt":
        root.chmod(0o700)
    return ipc.Endpoint("p-" + ipc.secrets.token_hex(8), root)


class NativeProtocol(unittest.TestCase):
    def setUp(self):
        self.endpoint = _native_endpoint(self)
        self.key = ipc.new_key()
        self.digest = "f"*64
        self.calls = []
        self.guard = threading.Lock()

    def handler(self, body, context):
        context.check()
        with self.guard:
            self.calls.append((context.connection_id, body))
        return {"echo": body}

    def launch(self, **kw):
        srv = ipc.LocalServer(self.endpoint, self.key, self.digest, kw.pop("handler", self.handler), **kw)
        srv.start()
        self.addCleanup(srv.close)
        return srv

    def open(self, **kw):
        c = ipc.connect(self.endpoint, self.key, self.digest, **kw)
        self.addCleanup(c.close)
        return c

    def test_native_long_and_short_connections(self):
        srv = self.launch()
        with self.open() as c:
            for i in range(4):
                self.assertEqual(c.request({"value": i}), {"echo": {"value": i}})
        self.assertEqual(ipc.request_once(self.endpoint, self.key, self.digest, {"text": "合成"}),
                         {"echo": {"text": "合成"}})
        ids = [x[0] for x in self.calls]
        self.assertEqual(len(set(ids[:4])), 1)
        self.assertNotEqual(ids[0], ids[-1])
        self.assertTrue(srv.close())

    def test_native_separate_process_peer(self):
        srv = self.launch()
        source = (
            "import sys,json;sys.path.insert(0,sys.argv[1]);"
            "from memorystrata.local_ipc import Endpoint,request_once;"
            "q=json.load(sys.stdin);e=Endpoint(q['workspace'],q['root']);"
            "print(json.dumps(request_once(e,bytes.fromhex(q['key']),q['digest'],{'fixture':'child'})))")
        install = str(Path(memorystrata.__file__).parents[1])
        cfg = {"workspace": self.endpoint.workspace, "root": str(self.endpoint.runtime_dir),
               "key": self.key.hex(), "digest": self.digest}
        out = subprocess.run([sys.executable, "-I", "-c", source, install], input=json.dumps(cfg),
                             text=True, capture_output=True, timeout=20, check=True)
        self.assertEqual(json.loads(out.stdout), {"echo": {"fixture": "child"}})
        self.assertTrue(srv.close(5))

    def test_native_burst_zero_errors_or_replays(self):
        srv = self.launch(listeners=8, max_instances=64, frame_timeout=8)
        def burst(n):
            for i in range(8):
                body = {"thread": n, "counter": i}
                got = ipc.request_once(self.endpoint, self.key, self.digest, body, timeout=15)
                self.assertEqual(got, {"echo": body})
        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(burst, range(12)))
        self.assertEqual(len(self.calls), 96)
        self.assertEqual(len({(v["thread"], v["counter"]) for _, v in self.calls}), 96)
        self.assertTrue(srv.close(5))

    def test_native_rejects_wrong_key_version_and_digest(self):
        srv = self.launch()
        for key, digest, version, code in ((ipc.new_key(), self.digest, 1, "denied"),
                                           (self.key, "a"*64, 1, "program_mismatch"),
                                           (self.key, self.digest, 2, "protocol_mismatch")):
            with self.assertRaisesRegex(ipc.IPCError, code):
                ipc.connect(self.endpoint, key, digest, protocol_version=version)
        self.assertEqual(self.calls, [])
        self.assertTrue(srv.close())

    def test_native_oversized_response_does_not_execute_again(self):
        def large(body, context):
            self.calls.append((context.connection_id, body))
            return {"more": "x"*ipc.MAX_REQUEST}
        srv = self.launch(handler=large)
        with self.open() as c:
            with self.assertRaisesRegex(ipc.IPCError, "response_too_large"):
                c.request({"n": 1})
            with self.assertRaisesRegex(ipc.IPCError, "closed"):
                c.request({"n": 2})
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(srv.close())

    def test_native_oversized_unterminated_client_frame_no_callback(self):
        srv = self.launch(frame_timeout=2)
        # Use only this implementation's peer-checked private local transport
        # to send an ordinary synthetic over-limit frame to the fixture.
        native = ipc._win_connect if os.name == "nt" else ipc._unix_connect
        c = native(self.endpoint, time.monotonic()+3, stop_never)
        self.addCleanup(c.close)
        f = ipc._Frames(c, stop_never)
        ipc._client_auth(f, self.endpoint, self.key, self.digest, 1, time.monotonic()+3)
        c.write(b"x"*(ipc.MAX_REQUEST+1), time.monotonic()+3, stop_never)
        self.assertEqual(f.read(time.monotonic()+3), {"type": "error", "code": "frame_too_large"})
        c.close()
        self.assertEqual(self.calls, [])
        self.assertTrue(srv.close())

    def test_native_revoke_and_bounded_close_with_cooperative_callback(self):
        entered, done = threading.Event(), threading.Event()
        active = []
        def handler(body, context):
            active.append(context.connection_id)
            entered.set()
            context.cancelled.wait(5)
            done.set()
            return {"never": True}
        srv = self.launch(handler=handler, frame_timeout=8)
        c = self.open(timeout=8)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(c.request, {"unit": "synthetic"})
            self.assertTrue(entered.wait(2))
            self.assertTrue(srv.revoke(active[0]))
            self.assertTrue(done.wait(2))
            with self.assertRaises(ipc.IPCError):
                future.result(timeout=5)
        self.assertTrue(srv.close(5))

    def test_idle_monitor_and_first_instance_conflict(self):
        srv = self.launch(idle_timeout=.15, idle_ready=lambda: False)
        with self.assertRaises(ipc.IPCError):
            ipc.LocalServer(self.endpoint, self.key, self.digest, self.handler).start()
        self.assertTrue(srv.close(4))
        allowed = threading.Event()
        new = self.launch(idle_timeout=.15, idle_ready=allowed.is_set)
        self.assertFalse(new.wait(.25))
        allowed.set()
        self.assertTrue(new.wait(4))
        self.assertTrue(new.close())




class SyntheticPool(unittest.TestCase):
    """Actual public lifecycle using an explicitly synthetic byte-channel pool."""
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.endpoint = ipc.Endpoint("synthetic-pool", self.root)
        self.key, self.digest = ipc.new_key(), "a"*64
        pending = queue.Queue(16)

        class Listener:
            def __init__(self, *_):
                self.closed = False

            def accept(self, *args):
                cancelled = args[-1]
                while True:
                    try:
                        return pending.get(timeout=ipc._remaining(None, cancelled))
                    except queue.Empty:
                        continue

            def close(self):
                self.closed = True

        def synthetic_connect(_endpoint, deadline, cancelled):
            client, server = _pair()
            while True:
                try:
                    pending.put(server, timeout=ipc._remaining(deadline, cancelled))
                    return client
                except queue.Full:
                    continue

        listener_name = "_WinListener" if os.name == "nt" else "_UnixListener"
        connector_name = "_win_connect" if os.name == "nt" else "_unix_connect"
        self.enterContext(patch.object(ipc, listener_name, Listener))
        self.enterContext(patch.object(ipc, connector_name, synthetic_connect))

    def test_fixed_pool_contexts_and_close(self):
        lock = threading.Lock()
        peak = active = 0
        ids = set()
        def echo(body, context):
            nonlocal peak, active
            with lock:
                active += 1
                peak = max(peak, active)
                ids.add(context.connection_id)
            try:
                time.sleep(.01)
                context.check()
                return body
            finally:
                with lock:
                    active -= 1
        server = ipc.LocalServer(self.endpoint, self.key, self.digest, echo, listeners=3)
        server.start()
        self.addCleanup(server.close)
        with ThreadPoolExecutor(max_workers=8) as pool:
            values = list(pool.map(lambda i: ipc.request_once(
                self.endpoint, self.key, self.digest, {"i": i}), range(24)))
        self.assertEqual(values, [{"i": i} for i in range(24)])
        self.assertEqual(len(ids), 24)
        self.assertGreater(peak, 0)
        self.assertLessEqual(peak, 3)
        self.assertTrue(server.close(2))
        self.assertTrue(server.stopped)

    def test_close_does_not_claim_uncooperative_callback_stopped(self):
        entered, release = threading.Event(), threading.Event()
        def callback(body, context):
            entered.set()
            release.wait(2)
            return {"late": True}
        srv = ipc.LocalServer(self.endpoint, self.key, self.digest, callback, listeners=1,
                              frame_timeout=3).start()
        self.addCleanup(srv.close)
        self.addCleanup(release.set)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(ipc.request_once, self.endpoint, self.key, self.digest, {"n":1})
            self.assertTrue(entered.wait(1))
            self.assertFalse(srv.close(.05))  # cannot kill trusted arbitrary callback
            self.assertFalse(srv.stopped)
            release.set()
            with self.assertRaises(ipc.IPCError):
                future.result(timeout=2)
        self.assertTrue(srv.close(2))

    def test_wait_and_stopped_do_not_claim_failed_listener_cleanup_verified(self):
        server = ipc.LocalServer(self.endpoint, self.key, self.digest, lambda x,_: x,
                                 listeners=1).start()
        self.addCleanup(server.close)
        with patch.object(server._listener, "close", side_effect=OSError("synthetic cleanup failure")):
            self.assertFalse(server.close(2))
        self.assertFalse(server.wait(1))
        self.assertFalse(server.stopped)

    def test_connection_close_failure_is_persistent_and_not_retried(self):
        class Channel:
            calls = 0

            def close(self):
                self.calls += 1
                raise OSError("synthetic ordinary cleanup failure")
        channel = Channel()
        client = ipc.LocalConnection(channel, threading.Event(), None, 2)
        self.assertFalse(client.close(1))
        self.assertFalse(client.close(1))
        self.assertEqual(channel.calls, 1)

    def test_all_shutdown_observers_agree_when_native_state_unverified(self):
        server = ipc.LocalServer(self.endpoint, self.key, self.digest, lambda x,_: x,
                                 listeners=1).start()
        self.addCleanup(server.close)
        self.assertTrue(server.close(2))
        self.assertTrue(server.wait(1))
        self.assertTrue(server.stopped)
        # Model the verdict only; no native I/O, handles or OS state fabricated.
        with patch.object(ipc, "_native_shutdown_verified", return_value=False):
            self.assertFalse(server.close(1))
            self.assertFalse(server.wait(1))
            self.assertFalse(server.stopped)

    def test_idle_waits_for_trusted_condition_and_closes(self):
        allow = threading.Event()
        srv = ipc.LocalServer(self.endpoint, self.key, self.digest, lambda x,_: x,
                             listeners=2, idle_timeout=.05, idle_ready=allow.is_set).start()
        self.addCleanup(srv.close)
        self.assertFalse(srv.wait(.2))
        allow.set()
        self.assertTrue(srv.wait(2))
        self.assertTrue(srv.close(1))


if __name__ == "__main__":
    unittest.main()
