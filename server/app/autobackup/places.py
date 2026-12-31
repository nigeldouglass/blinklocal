"""The two kinds of place a backup can go. Both offer the same few
actions, and raise PlaceError with a sentence a person can act on.

Paths are given with "/" and always start inside the backup's folder."""

import io
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import threading
import time
import uuid

import smbclient
from smbprotocol import exceptions as smb

log = logging.getLogger("blinklocal.autobackup")
# It logs every packet's outline at info level.
logging.getLogger("smbprotocol").setLevel(logging.WARNING)
logging.getLogger("spnego").setLevel(logging.WARNING)

CHUNK = 1024 * 1024
TIMEOUT = 15
SILENT = 60          # seconds without an answer before giving up
NO_SHARE = "There is no shared folder with that name on the network drive."
NO_ANSWER = ("The network drive didn't answer. Check that it is on, that file "
             "sharing (SMB) is turned on, and the address.")
MARKER = ".blink-backup.json"
BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class PlaceError(Exception):
    pass


class Stopped(Exception):
    """Someone pressed Stop."""


def clean_name(value, what):
    value = str(value or "").strip()
    if not value or BAD.search(value) or value.strip(". ") == "" or len(value) > 80:
        raise PlaceError(f"Check the {what}.")
    return value


def clean_folder(value):
    parts = [p for p in re.split(r"[\\/]+", str(value or "").strip()) if p]
    return "/".join(clean_name(p, "folder") for p in parts)


def home_address(server):
    """The server's address, which must be on the home network."""
    server = str(server or "").strip()
    server = re.sub(r"^(?:smb:)?[\\/]+", "", server).rstrip("\\/")
    if not re.fullmatch(r"[A-Za-z0-9.:_-]{1,253}", server):
        raise PlaceError("Check the address. It looks like 192.168.1.20.")
    try:
        found = socket.getaddrinfo(server, 445, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PlaceError("That name can't be found. Use the address in numbers, "
                         "such as 192.168.1.20.") from exc
    address = found[0][4][0]
    ip = ipaddress.ip_address(address.split("%")[0])
    if not ip.is_private or ip.is_unspecified:
        raise PlaceError("The address must be on your home network.")
    return address


class _Place:
    def sizes(self, folder):
        """{name: (size, modified)} of the files in one folder, and the
        names of the folders in it."""
        files, folders = {}, []
        try:
            for e in self._scan(folder):
                if e.name in (".", "..") or e.is_symlink():
                    continue
                if e.is_dir():
                    folders.append(e.name)
                elif not e.name.endswith(".part"):
                    info = e.stat()
                    files[e.name] = (info.st_size, info.st_mtime)
        except Exception as exc:  # noqa: BLE001 - turned into a sentence
            if self._missing(exc):
                return {}, []
            raise self._told(exc) from exc
        return files, folders

    def read(self, name, most=64 * 1024 * 1024):
        """A small file's bytes, or None when it isn't there."""
        try:
            with self._open(name, "rb") as f:
                return f.read(most)
        except Exception as exc:  # noqa: BLE001
            if self._missing(exc):
                return None
            raise self._told(exc) from exc

    def open(self, name):
        try:
            return self._open(name, "rb")
        except Exception as exc:  # noqa: BLE001
            raise self._told(exc) from exc

    def write(self, name, source, step=lambda n: None):
        """Copy a path or bytes. The file gets its name only when it is
        whole. Returns False when the source has gone."""
        try:
            src = io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")
        except OSError:
            return False
        part, done = name + ".part", 0
        with src:
            try:
                self._mkdir(name.rpartition("/")[0])
                with self._open(part, "wb") as out:
                    while data := src.read(CHUNK):
                        out.write(data)
                        done += len(data)
                        step(len(data))
                if self._size(part) != done:
                    raise PlaceError("A file didn't arrive whole. The backup will try again.")
                self._replace(part, name)
            except BaseException as exc:
                try:
                    self._remove(part)
                except Exception:  # noqa: BLE001 - the first problem matters
                    pass
                if isinstance(exc, (PlaceError, Stopped)) or not isinstance(exc, Exception):
                    raise
                raise self._told(exc) from exc
        return True

    def remove_folder(self, folder):
        files, folders = self.sizes(folder)
        for f in folders:
            self.remove_folder(f"{folder}/{f}")
        try:
            for f in files:
                self._remove(f"{folder}/{f}")
            self._rmdir(folder)
        except Exception as exc:  # noqa: BLE001
            raise self._told(exc) from exc

    def free(self):
        try:
            return self._free()
        except Exception:  # noqa: BLE001 - some servers don't say
            return None

    def marker(self):
        """The id this app left when the folder was chosen, or None."""
        try:
            return str(json.loads(self.read(MARKER) or b"{}").get("id") or "") or None
        except (ValueError, AttributeError):
            return None

    def prepare(self):
        """Check that files can be written here, and return its id."""
        self.write(".blink-test", b"x")
        try:
            self._remove(".blink-test")
        except Exception as exc:  # noqa: BLE001
            raise self._told(exc) from exc
        found = self.marker()
        if not found:
            found = uuid.uuid4().hex
            self.write(MARKER, json.dumps({"id": found}).encode())
        return found

    def close(self):
        pass


class Folder(_Place):
    """A folder on the server, or whatever Docker has mounted there."""

    def __init__(self, root):
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise PlaceError("The backup folder isn't there. Is the drive connected?")

    def _path(self, name):
        path = os.path.join(self.root, *[p for p in name.split("/") if p])
        if os.path.commonpath([self.root, os.path.realpath(path)]) != self.root:
            raise PlaceError("A folder in the backup leads outside it.")
        return path

    def _scan(self, folder):
        with os.scandir(self._path(folder)) as it:
            return [e for e in it if not e.is_symlink()]

    def _open(self, name, mode):
        return open(self._path(name), mode)

    def _mkdir(self, folder):
        os.makedirs(self._path(folder), exist_ok=True)

    def _size(self, name):
        return os.path.getsize(self._path(name))

    def _replace(self, a, b):
        os.replace(self._path(a), self._path(b))

    def _remove(self, name):
        os.remove(self._path(name))

    def _rmdir(self, name):
        os.rmdir(self._path(name))

    def _free(self):
        return shutil.disk_usage(self.root).free

    @staticmethod
    def _missing(exc):
        return isinstance(exc, FileNotFoundError)

    @staticmethod
    def _told(exc):
        if isinstance(exc, PlaceError):
            return exc
        log.warning("backup folder: %s", exc)
        if getattr(exc, "errno", None) == 28:
            return PlaceError("The backup drive is full.")
        if isinstance(exc, PermissionError):
            return PlaceError("The app isn't allowed to write in the backup folder.")
        return PlaceError("The backup folder can't be used. Is the drive connected?")


# smbclient keeps one setting for the whole program: see Share.
_signing_in = threading.Lock()


class Share(_Place):
    """A folder shared by a NAS, a router or another computer (SMB)."""

    def __init__(self, server, share, folder="", username="", password="", port=445):
        share, folder = clean_name(share, "shared folder"), clean_folder(folder)
        address = home_address(server)
        self.cache = {}
        self.kw = {"port": port, "connection_cache": self.cache,
                   "connection_timeout": TIMEOUT}
        self.dead = False
        self.root = f"\\\\{address}\\{share}"
        self.folder = folder
        self._closed = threading.Event()
        threading.Thread(target=self._watch, daemon=True, name="share-watch").start()
        try:
            # A guest has no key to sign with, so signing, and the check
            # that depends on it, need a name.
            smbclient.register_session(
                address, username=username or "guest", password=password or "",
                require_signing=bool(username), **self.kw)
            with _signing_in:
                rules = smbclient.ClientConfig()
                rules.require_secure_negotiate = bool(username)
                try:
                    smbclient.listdir(self.root, **self.kw)
                except OSError as exc:
                    if exc.errno == 2:
                        raise PlaceError(NO_SHARE) from exc
                    raise
                finally:
                    rules.require_secure_negotiate = True
            if folder:
                smbclient.makedirs(self._path(""), exist_ok=True, **self.kw)
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise self._told(exc) from exc

    def _path(self, name):
        if self.dead:       # smbclient would try to connect again
            raise PlaceError(NO_ANSWER)
        parts = [p for p in f"{self.folder}/{name}".split("/") if p]
        if ".." in parts:
            raise PlaceError("A name in the backup isn't valid.")
        return "\\".join([self.root, *parts])

    def _scan(self, folder):
        return smbclient.scandir(self._path(folder), **self.kw)

    def _open(self, name, mode):
        return smbclient.open_file(self._path(name), mode=mode, share_access="r", **self.kw)

    def _mkdir(self, folder):
        smbclient.makedirs(self._path(folder), exist_ok=True, **self.kw)

    def _size(self, name):
        return smbclient.stat(self._path(name), **self.kw).st_size

    def _replace(self, a, b):
        smbclient.replace(self._path(a), self._path(b), **self.kw)

    def _remove(self, name):
        smbclient.remove(self._path(name), **self.kw)

    def _rmdir(self, name):
        smbclient.rmdir(self._path(name), **self.kw)

    def _free(self):
        return smbclient.stat_volume(self._path(""), **self.kw).caller_available_size

    def _watch(self):
        """Hang up on a server that has stopped answering: one that lost
        its power never says so, and smbclient would wait for ever."""
        waiting = {}
        while not self._closed.wait(min(5, SILENT / 4)):
            for conn in list(self.cache.values()):
                try:
                    ids = [i for i, r in list(conn.outstanding_requests.items()) if r.response is None]
                    first, since = waiting.get(id(conn), (None, 0))
                    if not ids or min(ids) != first:
                        waiting[id(conn)] = (min(ids) if ids else None, time.monotonic())
                    elif time.monotonic() - since > SILENT:
                        log.warning("network share: no answer for %d seconds", SILENT)
                        self.dead = True
                        conn.transport._sock.shutdown(socket.SHUT_RDWR)
                        return
                except (AttributeError, OSError, RuntimeError):
                    continue        # already closed, or changed as we looked

    def close(self):
        try:
            if self.dead:
                for conn in self.cache.values():    # no goodbyes: nobody answers
                    conn.transport.close()
            else:
                smbclient.reset_connection_cache(fail_on_error=False, connection_cache=self.cache)
        except Exception:  # noqa: BLE001 - it is going away anyway
            pass
        self._closed.set()

    @staticmethod
    def _missing(exc):
        return isinstance(exc, (FileNotFoundError, smb.ObjectNameNotFound, smb.ObjectPathNotFound)) \
            or getattr(exc, "errno", None) == 2

    @staticmethod
    def _told(exc):
        if isinstance(exc, PlaceError):
            return exc
        text = str(exc)
        log.warning("network share: %s %s", type(exc).__name__, getattr(exc, "ntstatus", ""))
        if isinstance(exc, smb.LogonFailure) or "LOGON_FAILURE" in text or "guest" in text.lower():
            return PlaceError("The network drive didn't accept the username and password.")
        if isinstance(exc, smb.BadNetworkName) or "BAD_NETWORK_NAME" in text:
            return PlaceError(NO_SHARE)
        if isinstance(exc, (smb.AccessDenied, PermissionError)) or getattr(exc, "errno", None) in (13, 30) \
                or getattr(exc, "ntstatus", None) in (0xC0000022, 0xC00000A2):   # denied, read only
            return PlaceError("This username isn't allowed to write in the shared folder.")
        if isinstance(exc, smb.DiskFull) or getattr(exc, "errno", None) == 28 or "DISK_FULL" in text:
            return PlaceError("The network drive is full.")
        return PlaceError(NO_ANSWER)
