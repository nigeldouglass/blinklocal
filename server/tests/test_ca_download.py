"""The certificate a phone installs must still download."""

import asyncio
import pathlib
import tempfile
import unittest
from unittest import mock

from app import main


class CaDownloadTests(unittest.TestCase):
    def test_certificate_is_served_as_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "ca.pem").write_text("test")
            with mock.patch.object(main.tls, "cert_dir", return_value=pathlib.Path(d)):
                res = asyncio.run(main.download_ca())
        self.assertEqual(res.media_type, "application/x-pem-file")
        self.assertIn("BlinkLocalCA.pem", res.headers["content-disposition"])


if __name__ == "__main__":
    unittest.main()
