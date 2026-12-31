"""Looking through an uploaded zip, and unpacking what was chosen.

Nothing in the zip is trusted. Names must match layout.py, each file is
written under a name this module builds, and never more than its stated
size. Videos, pictures and settings must look like what they claim to be.
"""

import datetime as dt
import json
import os
import shutil
import zipfile

from . import checks, layout

MAX_FILES = 500_000
MAX_JSON = 64 * 1024 * 1024
ROOM = 500 * 1024 * 1024        # left free on the disk
CHUNK = 1024 * 1024


class BadBackup(ValueError):
    """Shown to the person as it is."""


def _root(names):
    """The folder in the zip the backup sits in: usually none, or one when
    a computer unpacked the backup and it was zipped again."""
    found = [n for n in names if n.split("/")[-1] == layout.README
             and n.count("/") <= 1 and not n.startswith("__MACOSX")]
    if len(found) != 1:
        raise BadBackup("This isn't a backup from this app. Choose the zip that "
                        "the Backup page made.")
    return found[0][:-len(layout.README)]


class Backup:
    def __init__(self, path):
        try:
            # A path, or a backup folder made to look like a zip.
            self.zip = zipfile.ZipFile(path) if isinstance(path, str) else path
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise BadBackup("This file isn't a zip, or it didn't arrive whole.") from exc
        infos = self.zip.infolist()
        if len(infos) > MAX_FILES:
            raise BadBackup("This zip holds too many files.")
        root = _root([i.filename for i in infos])
        self.files, self.index_info, self.made = {}, None, None
        self.unknown, self._problems = 0, None
        for info in infos:
            if info.is_dir() or not info.filename.startswith(root):
                continue
            name = info.filename[len(root):]
            if name == layout.README:
                self.made = "%04d-%02d-%02dT%02d:%02d" % info.date_time[:5]
            elif name == layout.INDEX:
                self.index_info = info
            elif layout.part_of(name) and not info.flag_bits & 1:
                if name in self.files:
                    raise BadBackup("This zip holds the same file twice.")
                self.files[name] = info
            elif name != "clips.csv" and not name.split("/")[-1].startswith("."):
                self.unknown += 1

    def close(self):
        self.zip.close()

    def _json(self, info):
        if info.file_size > MAX_JSON:
            raise BadBackup("A file in this backup is too large to be right.")
        try:
            return json.loads(self.zip.read(info).decode("utf-8"))
        except (zipfile.BadZipFile, ValueError, RecursionError, NotImplementedError, EOFError) as exc:
            raise BadBackup("This backup is damaged.") from exc

    def clips(self):
        """{id: record} from the backup's own list of clips."""
        if self.index_info is None:
            return {}
        data = self._json(self.index_info)
        clips = data.get("clips") if isinstance(data, dict) else None
        return {k: v for k, v in (clips if isinstance(clips, dict) else {}).items()
                if isinstance(v, dict) and str(v.get("id")) == k
                and isinstance(v.get("camera"), str)
                and isinstance(v.get("timestamp"), str)
                and layout.part_of(f"clips/{k}.mp4") == "videos"}

    def summary(self, data_dir):
        parts = {p: {"files": 0, "bytes": 0, "new": 0} for p in layout.PARTS}
        for name, info in self.files.items():
            row = parts[layout.part_of(name)]
            row["files"] += 1
            row["bytes"] += info.file_size
            row["new"] += not os.path.exists(os.path.join(data_dir, name))
        videos = {n[6:-4] for n in self.files if layout.part_of(n) == "videos"}
        cameras = sorted({c["camera"].strip() for i, c in self.clips().items() if i in videos})
        return {"made": self.made, "parts": parts, "cameras": cameras,
                "unknown": self.unknown,
                "problems": sorted({(checks.label(n), layout.part_of(n), why)
                                    for n, why in self.problems().items()}),
                "keeps_blink": os.path.exists(os.path.join(data_dir, "blink_tokens.json"))
                and "blink_tokens.json" in self.files}

    def problems(self):
        """{name: what is wrong} for the settings and key files."""
        if self._problems is None:
            out, certs = {}, {}
            for name, info in self.files.items():
                if layout.part_of(name) not in ("settings", "keys"):
                    continue
                if info.file_size > checks.MAX_SMALL:
                    out[name] = "It is too large to be right."
                    continue
                try:
                    body = self.zip.read(info)
                except (zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, ValueError):
                    out[name] = "It is damaged."
                    continue
                if name.startswith("certs/"):
                    certs[name] = body
                elif wrong := checks.problem(name, body):
                    out[name] = wrong
            bad = checks.certificates(certs)
            if bad or any(n.startswith("certs/") for n in out):
                out.update({n: bad or "Part of it is damaged." for n in certs})
            self._problems = out
        return self._problems

    def wanted(self, parts, data_dir, tags):
        """The files worth unpacking: those that are missing here, and
        those that take the place of what is here. Files that make no
        sense are left out, and a Blink sign-in here is kept: the one in
        the backup is older and Blink may have ended it."""
        blink = os.path.exists(os.path.join(data_dir, "blink_tokens.json"))
        return {n: i for n, i in self.files.items() if layout.part_of(n) in parts
                and n not in self.problems() and not (blink and n.startswith("blink_"))
                and (layout.replaces(n, tags) or not os.path.exists(os.path.join(data_dir, n)))}

    def unpack(self, wanted, folder, step=lambda n: None):
        """Write the files under `folder`. Returns names left out because
        they are damaged."""
        need = sum(i.file_size for i in wanted.values())
        if shutil.disk_usage(os.path.dirname(folder)).free < need + ROOM:
            raise BadBackup("There isn't enough space on the server to unpack this backup.")
        damaged = []
        for name, info in wanted.items():
            path = os.path.join(folder, *name.split("/"))
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            if not self._write(info, path):
                damaged.append(name)
                try:
                    os.remove(path)
                except OSError:
                    pass
            step(info.file_size)
        return damaged

    def _write(self, info, path):
        done, first = 0, b""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out, self.zip.open(info) as src:
                while data := src.read(CHUNK):
                    done += len(data)
                    if done > info.file_size:
                        return False
                    first = first or data[:12]
                    out.write(data)
        except (zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, ValueError):
            return False            # a checksum that is wrong, for one
        if done != info.file_size:
            return False
        if path.endswith(".mp4"):
            return first[4:8] == b"ftyp"
        if path.endswith(".jpg"):
            return first[:2] == b"\xff\xd8"
        if path.endswith(".json"):
            try:
                with open(path, encoding="utf-8") as f:
                    return done <= MAX_JSON and isinstance(json.load(f), (dict, list))
            except (ValueError, RecursionError):
                return False
        return True


def write_plan(folder, clips, **more):
    with open(os.path.join(folder, "plan.json"), "w", encoding="utf-8") as f:
        json.dump({"clips": clips, "asked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                   **more}, f)
