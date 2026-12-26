"""Ordinary synthetic client retirement contracts; no native transport."""

from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config


@unittest.skipUnless(which("git"), "ordinary Git-backed fixture required")
class ClientCloseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.client = Client(Workspace.create(root / "vault", default_config("unit")), "unit")
        self.addCleanup(self.client.close)

    def test_normal_close_revokes_original_session(self):
        client = self.client
        self.assertTrue(client.gate._live(client.session, client.scope))
        self.assertIsNone(client.close())
        self.assertFalse(client.gate._live(client.session, client.scope))

    def test_release_exception_is_propagated_but_session_is_revoked(self):
        client = self.client
        failure = RuntimeError("synthetic release failure")
        with patch.object(client.w, "release_thread", side_effect=failure) as release, \
                patch.object(client.gate, "revoke", wraps=client.gate.revoke) as revoke:
            with self.assertRaises(RuntimeError) as caught:
                client.close()
            self.assertIs(caught.exception, failure)
            release.assert_called_once_with(client.session)
            revoke.assert_called_once_with(client.session)
        self.assertFalse(client.gate._live(client.session, client.scope))

    def test_revoke_exception_is_propagated(self):
        client = self.client
        failure = RuntimeError("synthetic revoke failure")
        with patch.object(client.w, "release_thread", wraps=client.w.release_thread) as release, \
                patch.object(client.gate, "revoke", side_effect=failure) as revoke:
            with self.assertRaises(RuntimeError) as caught:
                client.close()
            self.assertIs(caught.exception, failure)
            release.assert_called_once_with(client.session)
            revoke.assert_called_once_with(client.session)
        # No assertion of successful revocation or physical deletion when the
        # cleanup call fails. The ordinary fixture cleanup runs unpatched.
