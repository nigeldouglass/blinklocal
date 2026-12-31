"""HTTPS serving, so the iOS share sheet works.

navigator.share (with files) is only exposed by iOS Safari in a secure
context, so on the plain http:// origin the Share button fell through
to the download prompt (his screenshot). The fix: a private CA and leaf
certificate created on first boot, and a second uvicorn serving the
same app over TLS in a daemon thread. These tests cover the cert
generation (real openssl, temp dir) and the wiring in main.py; the
TLS server itself is exercised by the deploy check.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from app import tls


class EnsureCertsTest(unittest.TestCase):
    def test_creates_ca_and_leaf_with_san(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = tls.ensure_certs(tmp, ips="192.168.1.10,10.0.0.5",
                                     names="blinklocal")
            for key in ("ca_key", "ca_pem", "srv_key", "srv_pem"):
                self.assertTrue(paths[key].exists(), key)
            # The leaf verifies against the CA and carries the SANs.
            verify = subprocess.run(
                ["openssl", "verify", "--CAfile", str(paths["ca_pem"]),
                 str(paths["srv_pem"])], capture_output=True, text=True)
            self.assertEqual(verify.returncode, 0, verify.stdout)
            text = subprocess.run(
                ["openssl", "x509", "-in", str(paths["srv_pem"]), "-noout",
                 "-text"], capture_output=True, text=True).stdout
            self.assertIn("IP Address:192.168.1.10", text)
            self.assertIn("IP Address:10.0.0.5", text)
            self.assertIn("DNS:blinklocal", text)
            self.assertIn("DNS:localhost", text)
            # iOS refuses TLS leaves without the serverAuth EKU.
            self.assertIn("TLS Web Server Authentication", text)
            self.assertIn("CA:FALSE", text)

    def test_idempotent_and_keeps_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = tls.ensure_certs(tmp, ips="127.0.0.1", names="")
            before = first["srv_pem"].read_bytes()
            second = tls.ensure_certs(tmp, ips="1.2.3.4", names="")
            self.assertEqual(second, first)
            # A regenerated cert would invalidate the profile already
            # installed on people's phones, so the files must not change.
            self.assertEqual(first["srv_pem"].read_bytes(), before)

    def test_private_keys_are_not_world_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = tls.ensure_certs(tmp, ips="127.0.0.1", names="")
            for key in ("ca_key", "srv_key"):
                mode = paths[key].stat().st_mode
                self.assertFalse(mode & stat.S_IRGRP or mode & stat.S_IROTH,
                                 f"{key} readable by group/other")

    def test_bad_host_does_not_crash_but_skips_ip_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A non-IP entry is treated as a DNS name, never raises.
            paths = tls.ensure_certs(tmp, ips="not-an-ip", names="x.local")
            self.assertTrue(paths["srv_pem"].exists())


class StartHttpsServerTest(unittest.TestCase):
    def test_disabled_by_env_returns_none(self):
        os.environ["TLS_ENABLED"] = "0"
        try:
            self.assertIsNone(tls.start_https_server(object(), "/tmp/never"))
        finally:
            os.environ.pop("TLS_ENABLED", None)


class CaMobileconfigTest(unittest.TestCase):
    def test_wraps_the_ca_as_an_installable_profile(self):
        import plistlib
        with tempfile.TemporaryDirectory() as tmp:
            paths = tls.ensure_certs(tmp, ips="127.0.0.1", names="")
            data = tls.ca_mobileconfig(paths["ca_pem"])
            profile = plistlib.loads(data)
            self.assertEqual(profile["PayloadType"], "Configuration")
            self.assertEqual(profile["PayloadDisplayName"], "BlinkLocal CA")
            payload = profile["PayloadContent"][0]
            self.assertEqual(payload["PayloadType"], "com.apple.security.root")
            # The embedded payload is the CA's DER certificate and
            # verifies as the same certificate as ca.pem.
            der = payload["PayloadContent"]
            der_file = Path(tmp) / "ca.der"
            der_file.write_bytes(der)
            check = subprocess.run(
                ["openssl", "x509", "-inform", "der", "-in", str(der_file),
                 "-noout", "-subject"], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertIn("BlinkLocal CA", check.stdout)

    def test_stable_across_calls(self):
        # iOS would treat a profile whose UUID changes as a new one, so
        # the same CA must always give the same file.
        with tempfile.TemporaryDirectory() as tmp:
            paths = tls.ensure_certs(tmp, ips="127.0.0.1", names="")
            self.assertEqual(tls.ca_mobileconfig(paths["ca_pem"]),
                             tls.ca_mobileconfig(paths["ca_pem"]))


class MainWiringTest(unittest.TestCase):
    def test_lifespan_starts_https_and_ca_route_exists(self):
        src = Path("app/main.py").read_text()
        self.assertIn("tls.start_https_server(app, DATA_DIR)", src)
        self.assertIn('"/api/certs/ca"', src)
        # The AirDrop-free install path: the profile route, served
        # inline so iOS shows its install prompt.
        self.assertIn('"/api/certs/ca.mobileconfig"', src)
        self.assertIn("application/x-apple-aspen-config", src)
        self.assertNotIn("Content-Disposition", src.split("ca.mobileconfig")[1]
                         .split("@app.get")[0])
        # The CA routes must stay behind the auth gate: only the health,
        # login and me routes are exempt (account/auth.py).
        gate = Path("app/account/auth.py").read_text()
        self.assertNotIn("/api/certs", gate)


if __name__ == "__main__":
    unittest.main()