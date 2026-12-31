"""HTTPS for the web app, so the iOS share sheet works.

The clip "Share" button must open the iPhone's own
share sheet (AirDrop, Messages, Mail). That needs ``navigator.share``
with a file, which iOS Safari only exposes in a secure context, so an
``http://`` page never sees it and fell through to the download
prompt. Serving the app over HTTPS fixes it.

The certificate is a small private CA (created once, kept in
``DATA_DIR/certs``) signing a leaf cert whose SAN list covers the
addresses the app is reached on: localhost, the container hostname and
the ``BLINK_TLS_IPS`` / ``BLINK_TLS_NAMES`` environment lists. Each
person installs ``ca.pem`` on their phone once (Settings, Phone set-up shows
how); after that ``https://`` loads cleanly and no browser warning
appears.

``start_https_server`` runs a second uvicorn (TLS, ``lifespan="off"``
so the ASGI app is not booted twice) in a daemon thread. The plain
HTTP server started by the Docker CMD keeps running, so nothing that
works today breaks. If cert creation or the TLS bind fails, the app
logs and carries on over HTTP only.

The leaf renews itself (see ``renew_if_due``), signed by the same CA and
keeping its key, so phones that trust the CA notice nothing. The CA is
never replaced here: every phone would have to trust the new one first.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("blinklocal.tls")

# Addresses the leaf certificate is valid for, beyond localhost.
DEFAULT_TLS_IPS = "127.0.0.1"
DEFAULT_TLS_NAMES = "blinklocal,blinklocal.local"

CA_NAME = "BlinkLocal CA"

DAY = 86400
# Apple refuses a leaf that lasts longer than 825 days, even from a CA the
# person installed. Well under that, since renewing costs nothing.
LEAF_DAYS = 397
RENEW_DAYS = 60       # renew when this many days are left
CHECK_SECONDS = 12 * 3600

# How the last look went, for System health (see status).
_state = {"error": None, "restart": False}
_renewing = threading.Lock()


class CertProblem(RuntimeError):
    """Something the owner must put right. The text is shown to them."""


def cert_dir(data_dir: str | os.PathLike) -> Path:
    return Path(data_dir) / "certs"


def _run_openssl(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl failed: {proc.stderr.strip()[:300]}")


def _paths(data_dir: str | os.PathLike) -> dict[str, Path]:
    d = cert_dir(data_dir)
    return {"ca_key": d / "ca.key", "ca_pem": d / "ca.pem",
            "srv_key": d / "server.key", "srv_pem": d / "server.pem"}


def ensure_certs(data_dir: str | os.PathLike, ips: str | None = None,
                 names: str | None = None) -> dict[str, Path]:
    """Return the cert file paths, creating what is missing.

    Existing files are kept as they are. The CA above all: a new one
    would invalidate the profile already installed on people's phones, so it
    is only made when there is no trace of one. Key files are 0600.
    """
    paths = _paths(data_dir)
    d = cert_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    if all(p.exists() for p in paths.values()):
        return paths
    leaf = paths["srv_key"].exists() and paths["srv_pem"].exists()
    if not paths["ca_key"].exists() and not paths["ca_pem"].exists() and not leaf:
        _make_ca(paths)
    if not leaf:
        _make_leaf(paths, ips, names)
    return paths


def _make_ca(paths: dict[str, Path]) -> None:
    """Private CA, 10 years: the profile on phones should outlive
    routine rebuilds."""
    with tempfile.TemporaryDirectory(dir=paths["ca_pem"].parent, prefix=".new-") as tmp:
        ext, key, pem = (Path(tmp) / n for n in ("ca.ext", "ca.key", "ca.pem"))
        ext.write_text("basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n")
        _run_openssl(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                      "-keyout", str(key), "-out", str(pem), "-days", "3650",
                      "-subj", f"/CN={CA_NAME}", "-extensions", "v3_ca",
                      "-config", _openssl_cfg(ext)])
        key.chmod(0o600)
        os.replace(key, paths["ca_key"])
        os.replace(pem, paths["ca_pem"])
    log.info("created a certificate authority in %s", paths["ca_pem"].parent)


def _wanted_sans(ips: str | None, names: str | None) -> list[str]:
    """localhost always, plus configured IPs / names (deduped)."""
    sans = ["DNS:localhost", "IP:127.0.0.1"]
    for raw in (ips if ips is not None else os.environ.get("BLINK_TLS_IPS", DEFAULT_TLS_IPS)).split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            ipaddress.ip_address(raw)
            entry = f"IP:{raw}"
        except ValueError:
            entry = f"DNS:{raw}"
        if entry not in sans:
            sans.append(entry)
    for raw in (names if names is not None else os.environ.get("BLINK_TLS_NAMES", DEFAULT_TLS_NAMES)).split(","):
        raw = raw.strip()
        entry = f"DNS:{raw}"
        if raw and entry not in sans:
            sans.append(entry)
    return sans


def _sans_of(pem: Path) -> list[str]:
    """The addresses a certificate already covers, [] if unreadable."""
    proc = subprocess.run(["openssl", "x509", "-in", str(pem), "-noout", "-text"],
                          capture_output=True, text=True, timeout=30)
    lines = proc.stdout.splitlines()
    for i, line in enumerate(lines[:-1]):
        if "X509v3 Subject Alternative Name" in line:
            return [e.strip().replace("IP Address:", "IP:")
                    for e in lines[i + 1].split(",") if e.strip()]
    return []


def cert_ends(pem: Path) -> float | None:
    """When a certificate runs out (unix time), None if unreadable."""
    try:
        proc = subprocess.run(["openssl", "x509", "-in", str(pem), "-noout", "-enddate"],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode == 0:
            return float(ssl.cert_time_to_seconds(proc.stdout.strip().split("=", 1)[1]))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        log.warning("certificate date not read: %s", exc)
    return None


def ca_name(data_dir: str | os.PathLike) -> str:
    """What phones list the authority as. An older install made its own
    under the app's old name, and keeps it."""
    try:
        proc = subprocess.run(["openssl", "x509", "-in", str(_paths(data_dir)["ca_pem"]), "-noout",
                               "-subject", "-nameopt", "multiline"],
                              capture_output=True, text=True, timeout=30)
        for line in proc.stdout.splitlines():
            if "commonName" in line:
                return line.split("=", 1)[1].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return CA_NAME


def _pair_works(pem: Path, key: Path) -> bool:
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(pem, key)
        return True
    except (OSError, ValueError):   # ssl.SSLError is an OSError
        return False


def _signed_by(ca_pem: Path, pem: Path) -> bool:
    # Dates are looked at separately: an expired leaf still belongs to its CA.
    proc = subprocess.run(["openssl", "verify", "-no_check_time", "-CAfile", str(ca_pem),
                           str(pem)], capture_output=True, text=True, timeout=30)
    return proc.returncode == 0


def _make_leaf(paths: dict[str, Path], ips: str | None = None,
               names: str | None = None) -> None:
    """Sign a leaf with the CA there is, and swap it in once it is proven.

    Made in a folder of its own and checked before the old one goes, so a
    failure at any point leaves the working files alone. An existing key is
    kept: then only one file changes, and no crash can leave a certificate
    beside a key it doesn't match.
    """
    ca_key, ca_pem, srv_key, srv_pem = (
        paths[k] for k in ("ca_key", "ca_pem", "srv_key", "srv_pem"))
    for part, what in ((ca_key, "private key"), (ca_pem, "certificate")):
        if not part.exists():
            raise CertProblem(
                f"The {what} of the app's certificate authority (data/certs/{part.name}) "
                "is missing. Put it back from a backup.")
    ca_ends = cert_ends(ca_pem)
    if ca_ends is None or not _pair_works(ca_pem, ca_key):
        raise CertProblem(
            "The app's certificate authority (ca.pem and ca.key in data/certs) "
            "is damaged. Put both files back from a backup.")
    # Phones refuse a leaf that outlasts its CA.
    days = min(LEAF_DAYS, int((ca_ends - time.time()) / DAY))
    if days < 1:
        raise CertProblem("The app's certificate authority has run out.")

    # An address that works today keeps working after a renewal.
    sans = _wanted_sans(ips, names)
    if srv_pem.exists():
        sans += [e for e in _sans_of(srv_pem) if e not in sans]
    san_line = "subjectAltName=" + ",".join(sans)
    with tempfile.TemporaryDirectory(dir=srv_pem.parent, prefix=".new-") as tmp:
        ext, key, csr, pem = (Path(tmp) / n for n in
                              ("server.ext", "server.key", "server.csr", "server.pem"))
        # iOS refuses TLS leaf certificates without the serverAuth EKU (and
        # Apple platforms want CA:FALSE spelled out), so the https address
        # was still refused even with the CA trusted until these were in.
        ext.write_text(san_line + "\n"
                       "basicConstraints=CA:FALSE\n"
                       "keyUsage=critical,digitalSignature,keyEncipherment\n"
                       "extendedKeyUsage=serverAuth\n")
        kept = srv_key.exists() and _run_quietly(
            ["openssl", "pkey", "-in", str(srv_key), "-noout"])
        if not kept:
            _run_openssl(["openssl", "genrsa", "-out", str(key), "2048"])
            key.chmod(0o600)
        using = srv_key if kept else key
        _run_openssl(["openssl", "req", "-new", "-key", str(using), "-out", str(csr),
                      "-subj", "/CN=BlinkLocal"])
        _run_openssl(["openssl", "x509", "-req", "-in", str(csr),
                      "-CA", str(ca_pem), "-CAkey", str(ca_key),
                      "-set_serial", "0x" + secrets.token_hex(15),
                      "-out", str(pem), "-days", str(days), "-extfile", str(ext)])
        if not (_pair_works(pem, using) and _signed_by(ca_pem, pem)):
            raise RuntimeError("the new certificate did not pass its checks")
        if not kept:
            os.replace(key, srv_key)
        os.replace(pem, srv_pem)
    log.info("created TLS certificate in %s for %d days (%s)", srv_pem.parent, days, san_line)


def _run_quietly(args: list[str]) -> bool:
    return subprocess.run(args, capture_output=True, timeout=60).returncode == 0


# -- renewal ----------------------------------------------------------


def _new_address(paths: dict[str, Path]) -> bool:
    """SERVER_IP was set or changed after the certificate was made. Phones
    trust the CA, which stays, so nobody has to install anything again."""
    if not os.environ.get("BLINK_TLS_IPS") or not paths["ca_key"].exists():
        return False
    if not _signed_by(paths["ca_pem"], paths["srv_pem"]):
        return False            # their own certificate: leave it alone
    return bool(set(_wanted_sans(None, "")) - set(_sans_of(paths["srv_pem"])))


def renew_if_due(data_dir: str | os.PathLike, now: float | None = None) -> bool:
    """Renew the leaf if it is near its end, or not usable. True when it did.

    Raises CertProblem or RuntimeError when it is due and can't be done."""
    now = time.time() if now is None else now
    paths = _paths(data_dir)
    if not paths["srv_pem"].exists():
        return False            # https was never set up; ensure_certs does that
    ends = cert_ends(paths["srv_pem"])
    if ends is not None and _pair_works(paths["srv_pem"], paths["srv_key"]):
        if ends - now > RENEW_DAYS * DAY and not _new_address(paths):
            return False
        if paths["ca_pem"].exists():
            if not _signed_by(paths["ca_pem"], paths["srv_pem"]):
                raise CertProblem("The certificate (data/certs/server.pem) was not made "
                                  "by this app, so you have to renew it yourself.")
            ca_ends = cert_ends(paths["ca_pem"])
            if (ca_ends is not None and ends > now and ca_ends - ends < 2 * DAY
                    and not _new_address(paths)):
                return False    # as long as this CA allows; health warns of its end
    _make_leaf(paths)
    return True


def _reload(server, paths: dict[str, Path]) -> None:
    """Give the running server the new certificate. Open connections carry
    on; new ones get it. Done on the server's own thread, because that is
    where it starts a handshake from the same context."""
    context = getattr(server.config, "ssl", None)
    if context is None:
        return                  # not listening yet; it will read the new file
    done, failed = threading.Event(), []

    def load():
        try:
            context.load_cert_chain(paths["srv_pem"], paths["srv_key"])
        except Exception as exc:  # noqa: BLE001 - reported below
            failed.append(exc)
        done.set()

    listening = getattr(server, "servers", None)
    if not listening:
        raise RuntimeError("the https server is not running")
    listening[0].get_loop().call_soon_threadsafe(load)
    if not done.wait(30):
        raise RuntimeError("the https server did not answer")
    if failed:
        raise failed[0]


def _words(exc: Exception) -> str:
    return (str(exc) if isinstance(exc, CertProblem)
            else "Making the certificate failed. The server's log says why.")


def look_after(data_dir: str | os.PathLike, server=None) -> bool:
    """One look: renew if due, and put it to use. Never raises."""
    with _renewing:
        try:
            renewed = renew_if_due(data_dir)
            _state["error"] = None
        except Exception as exc:  # noqa: BLE001 - health tells the owner
            log.warning("the TLS certificate was not renewed: %s", exc)
            _state["error"] = _words(exc)
            return False
        if server is not None and (renewed or _state["restart"]):
            try:
                _reload(server, _paths(data_dir))
                _state["restart"] = False
                log.info("the https server is using the new certificate")
            except Exception as exc:  # noqa: BLE001 - a restart picks it up
                log.warning("the new TLS certificate needs a restart: %s", exc)
                _state["restart"] = True
        return renewed


def _keep_renewed(data_dir: str | os.PathLike, server) -> None:
    while True:
        time.sleep(CHECK_SECONDS)
        look_after(data_dir, server)


def status(data_dir: str | os.PathLike) -> dict:
    """For System health: when the CA ends, why the last renewal failed,
    and whether a new certificate is waiting for a restart."""
    return {"authority_ends": cert_ends(_paths(data_dir)["ca_pem"]), **_state}


def ca_mobileconfig(ca_pem: Path) -> bytes:
    """The CA certificate as an installable iOS profile (.mobileconfig).

    Safari on the iPhone installs this straight from the address bar
    (no AirDrop): signed in on the HTTP port, tap the link, and iOS
    offers to install the profile; the trust switch in Settings is
    still a manual step. The payload is the CA's DER certificate. UUIDs
    derive from the certificate fingerprint, so every request returns
    the same profile: iOS would treat a changing one as a new profile.
    """
    import hashlib
    import plistlib
    import uuid as uuid_mod

    proc = subprocess.run(
        ["openssl", "x509", "-in", str(ca_pem), "-outform", "der"],
        capture_output=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl failed: {proc.stderr.decode()[:300]}")
    der = proc.stdout
    fp = hashlib.sha256(der).hexdigest()
    ns = uuid_mod.NAMESPACE_URL
    profile = {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": "local.blinklocal.ca",
        "PayloadUUID": str(uuid_mod.uuid5(ns, "ca-profile-" + fp)),
        "PayloadDisplayName": ca_name(ca_pem.parent.parent),
        "PayloadOrganization": "BlinkLocal",
        "PayloadRemovalDisallowed": False,
        "PayloadContent": [{
            "PayloadType": "com.apple.security.root",
            "PayloadVersion": 1,
            "PayloadIdentifier": "local.blinklocal.ca.cert",
            "PayloadUUID": str(uuid_mod.uuid5(ns, "ca-cert-" + fp)),
            "PayloadCertificateFileName": "BlinkLocalCA.der",
            "PayloadContent": der,  # plistlib writes bytes as base64 <data>
        }],
    }
    return plistlib.dumps(profile)


def _openssl_cfg(ext_file: Path) -> str:
    """A minimal openssl.cnf that maps the ``v3_ca`` section to our ext file.

    ``-extensions v3_ca -extfile`` is not enough on its own: the config
    must define the section. LibreSSL on the Mac and OpenSSL 3 in the
    container both accept this shape.
    """
    cfg = ext_file.with_name(ext_file.stem + ".cnf")
    cfg.write_text(f"[ v3_ca ]\n{ext_file.read_text()}\n")
    return str(cfg)


def start_https_server(app, data_dir: str | os.PathLike, port: int | None = None):
    """Serve the app over HTTPS in a daemon thread; None if disabled.

    ``lifespan="off"`` is essential: the second server shares the same
    ASGI app, and booting its lifespan again would log in to Blink a
    second time and mount every router twice.
    """
    if os.environ.get("TLS_ENABLED", "1") == "0":
        return None
    port = port or int(os.environ.get("TLS_PORT", "8443"))
    try:
        try:
            paths = ensure_certs(data_dir)
        except Exception as exc:
            _state["error"] = _words(exc)
            raise
        look_after(data_dir)
        import uvicorn

        config = uvicorn.Config(
            app, host="0.0.0.0", port=port, log_level="info",
            access_log=True,
            ssl_certfile=str(paths["srv_pem"]), ssl_keyfile=str(paths["srv_key"]),
            lifespan="off",
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True,
                                  name="blink-https")
        thread.start()
        threading.Thread(target=_keep_renewed, args=(data_dir, server),
                         daemon=True, name="blink-cert").start()
        log.info("HTTPS server starting on port %d (certs in %s)", port,
                 cert_dir(data_dir))
        return server
    except Exception as e:  # never take the HTTP app down with it
        log.warning("HTTPS server not started (%s); the app stays on HTTP", e)
        return None