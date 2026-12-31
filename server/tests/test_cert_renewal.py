"""The https certificate renews itself, signed by the same authority.

Real openssl in temporary folders, and a real TLS server for the part
that swaps the certificate without a restart. Phones trust the authority,
so nothing here may ever change ca.pem.
"""

import asyncio
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="renew-test-"))

from app import tls
from app.health import checks

DAY = tls.DAY


def openssl(*args):
    return subprocess.run(["openssl", *args], capture_output=True, text=True).stdout


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        tls._state.update(error=None, restart=False)
        self.addCleanup(tls._state.update, error=None, restart=False)
        self.paths = tls.ensure_certs(self.dir, ips="10.0.0.5", names="old.local")

    def files(self):
        return {p.name: p.read_bytes() for p in tls.cert_dir(self.dir).iterdir()}

    def leaf(self, days):
        """Replace the leaf with one that has this many days left."""
        with mock.patch.object(tls, "LEAF_DAYS", days):
            tls._make_leaf(self.paths, "10.0.0.5", "old.local")

    def authority(self, days):
        folder = tls.cert_dir(self.dir)
        shutil.rmtree(folder)
        folder.mkdir()
        real = tls._run_openssl
        with mock.patch.object(tls, "_run_openssl", lambda a: real(
                [str(days) if x == "3650" else x for x in a])):
            tls.ensure_certs(self.dir, "127.0.0.1", "")

    def days_left(self):
        return (tls.cert_ends(self.paths["srv_pem"]) - time.time()) / DAY

    def trusted(self):
        """What a phone that trusts this authority checks."""
        return subprocess.run(["openssl", "verify", "-CAfile", str(self.paths["ca_pem"]),
                               str(self.paths["srv_pem"])], capture_output=True).returncode == 0


class RenewalTests(Base):
    def test_a_certificate_with_time_left_is_not_touched(self):
        before = self.files()
        self.assertFalse(tls.look_after(self.dir))
        self.assertEqual(self.files(), before)

    def test_a_new_address_is_added_and_the_authority_stays(self):
        ca = self.paths["ca_pem"].read_bytes()
        with mock.patch.dict(tls.os.environ, {"BLINK_TLS_IPS": "10.0.0.9,127.0.0.1"}):
            self.assertTrue(tls.look_after(self.dir))
            self.assertFalse(tls.look_after(self.dir))
        self.assertIn("IP:10.0.0.9", tls._sans_of(self.paths["srv_pem"]))
        self.assertIn("IP:10.0.0.5", tls._sans_of(self.paths["srv_pem"]))
        self.assertEqual(self.paths["ca_pem"].read_bytes(), ca)
        self.assertTrue(self.trusted())

    def test_renewed_well_before_the_end_by_the_same_authority(self):
        self.leaf(tls.RENEW_DAYS - 1)
        before = self.files()
        self.assertTrue(tls.look_after(self.dir))
        after = self.files()
        self.assertEqual({k for k in before if before[k] != after[k]}, {"server.pem"})
        self.assertEqual(set(after), set(before))       # nothing left lying about
        self.assertTrue(self.trusted())
        self.assertAlmostEqual(self.days_left(), tls.LEAF_DAYS, delta=0.1)
        self.assertGreater(tls.RENEW_DAYS, checks.CERT_DAYS)
        text = openssl("x509", "-in", str(self.paths["srv_pem"]), "-noout", "-text")
        self.assertIn("TLS Web Server Authentication", text)
        # An address that worked before still does.
        self.assertIn("IP Address:10.0.0.5", text)
        self.assertIn("DNS:old.local", text)
        self.assertFalse(tls.look_after(self.dir))

    def test_length_suits_an_iphone(self):
        self.assertLessEqual(tls.LEAF_DAYS, 825)
        self.assertLessEqual(self.days_left(), 825)

    def test_an_expired_certificate_is_renewed(self):
        self.assertTrue(tls.renew_if_due(self.dir, now=time.time() + 500 * DAY))

    def test_a_failed_renewal_leaves_every_file_alone(self):
        self.leaf(20)
        before = self.files()
        real = tls._run_openssl

        def broken(args):
            if "-req" in args:
                raise RuntimeError("openssl failed: no")
            real(args)

        for patch in (mock.patch.object(tls, "_run_openssl", broken),
                      mock.patch.object(tls, "_signed_by", side_effect=[True, False]),
                      mock.patch.object(tls.os, "replace", side_effect=OSError("disk full"))):
            with patch, self.assertLogs("blinklocal.tls", "WARNING"):
                self.assertFalse(tls.look_after(self.dir))
            self.assertEqual(self.files(), before)
            self.assertIn("log says why", tls.status(self.dir)["error"])
        self.assertTrue(tls.look_after(self.dir))       # tried again, and worked
        self.assertIsNone(tls.status(self.dir)["error"])

    def test_the_authority_is_never_replaced(self):
        self.leaf(20)
        kept = self.paths["ca_pem"].read_bytes()
        self.paths["ca_key"].unlink()
        before = self.files()
        with self.assertLogs("blinklocal.tls", "WARNING"):
            self.assertFalse(tls.look_after(self.dir))
        self.assertEqual(self.files(), before)
        self.assertIn("ca.key", tls.status(self.dir)["error"])
        # Nor when the app starts, with or without a leaf.
        tls.ensure_certs(self.dir)
        self.assertEqual(self.files(), before)
        self.paths["srv_pem"].unlink()
        with self.assertRaises(tls.CertProblem):
            tls.ensure_certs(self.dir)
        self.assertEqual(self.paths["ca_pem"].read_bytes(), kept)

    def test_a_damaged_authority_is_not_replaced(self):
        self.leaf(20)
        self.paths["ca_key"].write_text("rubbish")
        before = self.files()
        with self.assertLogs("blinklocal.tls", "WARNING"):
            self.assertFalse(tls.look_after(self.dir))
        self.assertEqual(self.files(), before)
        self.assertIn("damaged", tls.status(self.dir)["error"])

    def test_a_missing_leaf_comes_back_from_the_same_authority(self):
        kept = self.paths["ca_pem"].read_bytes()
        self.paths["srv_pem"].unlink()
        self.paths["srv_key"].unlink()
        tls.ensure_certs(self.dir, "127.0.0.1", "")
        self.assertEqual(self.paths["ca_pem"].read_bytes(), kept)
        self.assertTrue(self.trusted())
        self.assertEqual(self.paths["srv_key"].stat().st_mode & 0o077, 0)

    def test_a_damaged_leaf_is_made_again(self):
        for name in ("srv_pem", "srv_key"):
            self.paths[name].write_text("rubbish")
            self.assertTrue(tls.look_after(self.dir), name)
            self.assertTrue(self.trusted())
            self.assertTrue(tls._pair_works(self.paths["srv_pem"], self.paths["srv_key"]))

    def test_a_certificate_from_somewhere_else_is_left_alone(self):
        with tempfile.TemporaryDirectory() as other:
            theirs = tls.ensure_certs(other, "127.0.0.1", "")
            for name in ("srv_pem", "srv_key"):
                shutil.copy(theirs[name], self.paths[name])
        before = self.files()
        self.assertFalse(tls.look_after(self.dir))
        self.assertIsNone(tls.status(self.dir)["error"])
        with self.assertRaises(tls.CertProblem):
            tls.renew_if_due(self.dir, now=time.time() + 380 * DAY)
        self.assertEqual(self.files(), before)

    def test_never_outlasts_the_authority(self):
        self.authority(40)
        self.assertLessEqual(tls.cert_ends(self.paths["srv_pem"]),
                             tls.cert_ends(self.paths["ca_pem"]))
        before = self.files()
        self.assertFalse(tls.look_after(self.dir))      # not remade twice a day
        self.assertEqual(self.files(), before)
        self.assertIsNone(tls.status(self.dir)["error"])


class RunningServerTests(Base):
    """The part uvicorn plays: an asyncio server with a loop of its own."""

    def serve(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.paths["srv_pem"], self.paths["srv_key"])
        ready, loop = threading.Event(), asyncio.new_event_loop()
        out = SimpleNamespace(config=SimpleNamespace(ssl=context), servers=[])

        async def echo(reader, writer):
            while line := await reader.readline():
                writer.write(line)
                await writer.drain()

        async def go():
            out.servers.append(await asyncio.start_server(echo, "127.0.0.1", 0, ssl=context))
            out.port = out.servers[0].sockets[0].getsockname()[1]
            ready.set()

        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        asyncio.run_coroutine_threadsafe(go(), loop)
        self.assertTrue(ready.wait(10))
        self.addCleanup(loop.call_soon_threadsafe, loop.stop)
        return out

    def connect(self, port):
        phone = ssl.create_default_context(cafile=str(self.paths["ca_pem"]))
        phone.verify_flags &= ~ssl.VERIFY_X509_STRICT
        sock = phone.wrap_socket(socket.create_connection(("127.0.0.1", port), 10),
                                 server_hostname="127.0.0.1")
        self.addCleanup(sock.close)
        return sock

    def test_new_connections_get_the_new_certificate_and_old_ones_carry_on(self):
        self.leaf(20)
        server = self.serve()
        old = self.connect(server.port)
        self.assertTrue(tls.look_after(self.dir, server))
        self.assertFalse(tls.status(self.dir)["restart"])
        new = self.connect(server.port)
        self.assertNotEqual(old.getpeercert()["serialNumber"],
                            new.getpeercert()["serialNumber"])
        for sock in (old, new):
            sock.sendall(b"hello\n")
            self.assertEqual(sock.recv(100), b"hello\n")

    def test_a_new_key_is_taken_up_too(self):
        self.leaf(20)
        server = self.serve()
        self.paths["srv_key"].write_text("rubbish")
        self.assertTrue(tls.look_after(self.dir, server))
        self.connect(server.port)

    def test_when_it_cannot_be_swapped_a_restart_is_asked_for(self):
        self.leaf(20)
        server = self.serve()
        real, server.servers = server.servers, []
        with self.assertLogs("blinklocal.tls", "WARNING"):
            tls.look_after(self.dir, server)
        self.assertTrue(tls.status(self.dir)["restart"])
        server.servers = real
        tls.look_after(self.dir, server)                # tried again next time
        self.assertFalse(tls.status(self.dir)["restart"])


class HealthTextTests(unittest.TestCase):
    NOW = 1_800_000_000

    def bad(self, ends, **renewal):
        renewal = {"authority_ends": self.NOW + 3000 * DAY, "error": None,
                   "restart": False, **renewal}
        return {c["key"]: c for c in checks._certificate(
            ends and self.NOW + ends * DAY, renewal, self.NOW) if c["bad"]}

    def test_quiet_while_all_is_well(self):
        self.assertEqual(self.bad(400), {})
        self.assertEqual(self.bad(45, error="x"), {})   # a month left to try again
        self.assertEqual(self.bad(None), {})

    def test_a_renewal_that_keeps_failing_says_why(self):
        self.assertIn("ca.key is gone", self.bad(20, error="ca.key is gone")["certificate"]["message"])
        self.assertIn("Restart the app", self.bad(20)["certificate"]["message"])
        self.assertIn("certificate", self.bad(None, error="x"))

    def test_waiting_for_a_restart(self):
        self.assertEqual(list(self.bad(397, restart=True)), ["certrestart"])

    def test_the_authority_near_its_end(self):
        got = self.bad(20, authority_ends=self.NOW + 20 * DAY)
        self.assertEqual(list(got), ["authority"])
        for words in ("data/certs", "each phone", "never replaces it"):
            self.assertIn(words, got["authority"]["message"])


if __name__ == "__main__":
    unittest.main()
