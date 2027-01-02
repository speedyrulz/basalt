"""The models page's downloads: a model's pack fetched from Hugging Face, with the progress the page shows.

The pack's file name is not written down anywhere: the Hugging Face API lists the repository's .basalt files and the
model's own name picks the one that belongs to it (serve.model_catalog.belongs) — one file, or the parts NAME-01.basalt,
NAME-02.basalt, ... of a pack in parts. The listing is of one commit, which names each file's size and SHA-256, and the
bytes are asked for at that same commit; a file the listing gives no hash for is not downloaded. The bytes stream into
FILE.part beside the other packs, and every part is renamed into place together when all of them are whole and their
hashes match — the first part last, so a crash mid-promotion never leaves a first part whose rest is missing — and a half
download never looks like a pack. A download can be paused: its bytes stay in FILE.part beside FILE.part.json, a small
record of the hash they belong to. A resume reads them again for the hash and asks the origin for the rest with a Range
request; a part of a file with another hash is dropped before the download starts. One download runs at a time in a
server, and FILE.lock keeps another server on this machine from the same files; a model's record keeps its last state for
the page: resolving, downloading, verifying, paused, done, failed or cancelled.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import NamedTuple

from serve.model_catalog import _squash, belongs, documented_packs
from serve.util.file_lock import claim, release

CHUNK = 1 << 20                       # bytes per read: a progress update about every 40 ms at 25 MB/s
SPEED_WINDOW_S = 4.0                  # the speed shown is the last few seconds, not the whole download
RUNNING = ("resolving", "downloading", "verifying")  # one download at a time: these states hold the disk
HF_ORIGIN = "https://huggingface.co"
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-\d+/(\d+|\*)", re.I)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[!-~]+")        # printable ASCII without a space: what a header can carry
_PACK_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.basalt")   # a plain file name: no folder, drive or stream in it


class PackFile(NamedTuple):
    """One file of a pack, as the repository's listing at one commit names it."""
    name: str
    size: int
    sha256: str


class Pack(NamedTuple):
    """A model's pack in its repository: the commit it was listed at and its files in part order."""
    revision: str
    files: list[PackFile]

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files)


class DownloadError(Exception):
    """A download that cannot start, or could not finish: status is the HTTP code the route answers with."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class _Cancelled(Exception):
    """The page cancelled the download: its bytes are dropped."""


class _Paused(Exception):
    """The page paused the download: its bytes stay in FILE.part for a resume."""


def _headers() -> dict:
    headers = {"User-Agent": "basalt-serve"}
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            if not _TOKEN.fullmatch(token):
                raise DownloadError(f"{name} holds a character that no token has: set it again")
            headers["Authorization"] = f"Bearer {token}"
            break
    return headers


def _reason(e: Exception) -> str:
    """What went wrong, for the page. Another library's text can quote the request, and the request holds the token: of
    those only the type is told."""
    if isinstance(e, DownloadError):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        return f"Hugging Face answered HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return str(e.reason)
    return (e.strerror if isinstance(e, OSError) else None) or type(e).__name__


def _origin(url: str) -> tuple[str, str, int | None]:
    """The origin of a URL: its scheme, host and effective port. Credentials may travel only within one origin."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, (parts.hostname or "").lower(), port


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses a redirect from HTTPS to anything else, and follows the others without carrying the Authorization header to
    another origin: Hugging Face answers a file's address with a redirect to its storage, and the token is for
    huggingface.co alone — urllib would otherwise send it wherever the redirect points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(req.full_url)[0] == "https" and _origin(newurl)[0] != "https":
            raise DownloadError("Hugging Face redirected the download to an address without HTTPS")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(newurl) != _origin(req.full_url):
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_SafeRedirects)


def repo_path(pack_url) -> str | None:
    """owner/name of a Hugging Face repository URL, or None for anything else (the docs' pack field)."""
    try:
        parts = urllib.parse.urlsplit(str(pack_url or ""))
    except ValueError:
        return None
    if parts.netloc not in ("huggingface.co", "www.huggingface.co"):
        return None
    segments = [s for s in parts.path.split("/") if s]
    return "/".join(segments[:2]) if len(segments) >= 2 else None


def _common_prefix(model_id: str, name: str) -> int:
    """How far the squashed names agree: the closest name is the pack of a repository that lists several."""
    a, b = _squash(model_id), _squash(Path(str(name)).stem)
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _read_json(url: str, timeout: float):
    with _OPENER.open(urllib.request.Request(url, headers=_headers()), timeout=timeout) as r:
        return json.load(r)


def _listed(entry) -> PackFile | None:
    """The .basalt file a listing's entry names, at the repository's root; None for anything else. The hash is the one
    Git LFS stores the file under; a size or hash the listing does not give is 0 or ""."""
    if not isinstance(entry, dict) or entry.get("type") != "file":
        return None
    name, size, lfs = entry.get("path"), entry.get("size"), entry.get("lfs")
    if not isinstance(name, str) or not _PACK_NAME.fullmatch(name):
        return None
    sha256 = lfs.get("oid") if isinstance(lfs, dict) else None
    return PackFile(name, size if isinstance(size, int) and size > 0 else 0,
                    sha256 if isinstance(sha256, str) and _SHA256.fullmatch(sha256) else "")


_PART_NAME = re.compile(r"^(?P<base>.+)-(?P<index>\d\d)\.basalt$")


def _listing_packs(files: list[PackFile]) -> list[list[PackFile]]:
    """A repository listing's .basalt files by pack and in part order: one file for a pack in one file, or
    NAME-01.basalt, NAME-02.basalt, ... for a pack in parts. The engine names a pack by its first part (its header
    holds how many parts follow), so parts without their 01 or with a gap between them are no pack yet."""
    numbered: dict[str, dict[int, PackFile]] = {}
    packs: list[list[PackFile]] = []
    for file in files:
        match = _PART_NAME.match(file.name)
        if match is None:
            packs.append([file])
        else:
            numbered.setdefault(match.group("base"), {})[int(match.group("index"))] = file
    for parts in numbered.values():
        run: list[PackFile] = []
        while len(run) + 1 in parts:
            run.append(parts[len(run) + 1])
        if run and len(run) == max(parts):
            packs.append(run)
    return packs


def pick_pack(repo: str, model_id: str, timeout: float = 30.0) -> Pack:
    """repo's pack for model_id at the commit its main branch is on now: one file, or the pack in parts
    (NAME-01.basalt, NAME-02.basalt, ...). The model's name picks the pack among those listed."""
    api = f"{HF_ORIGIN}/api/models/{repo}"
    try:
        head = _read_json(f"{api}/revision/main", timeout)
        revision = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(revision, str) or not _COMMIT.fullmatch(revision):
            raise DownloadError(f"Hugging Face names no commit for {repo}")
        listing = _read_json(f"{api}/tree/{revision}", timeout)
    except DownloadError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise DownloadError(f"Hugging Face refuses {repo} (HTTP {e.code}); set HF_TOKEN for a gated repository", 502) from None
        if e.code == 404:
            raise DownloadError(f"Hugging Face has no repository {repo}", 404) from None
        raise DownloadError(f"Hugging Face listed {repo} with HTTP {e.code}", 502) from None
    except Exception as e:  # noqa: BLE001 - a network failure is the answer, whatever its type
        raise DownloadError(f"could not reach Hugging Face: {_reason(e)}", 502) from None
    files = [file for file in map(_listed, listing if isinstance(listing, list) else []) if file is not None]
    if not files:
        raise DownloadError(f"{repo} has no .basalt file", 404)
    mine = [pack for pack in _listing_packs(files) if belongs(model_id, pack[0].name)]
    if not mine:
        raise DownloadError(f"{repo} has no whole pack for {model_id}: {', '.join(file.name for file in files)}", 404)
    # the docs' own order picks among a model's published quantizations, smallest first, so the default is never a
    # bigger variant's accident; else the closest, largest name
    named = {pack[0].name: pack for pack in mine}
    chosen = next((named[name] for name in documented_packs(model_id) if name in named), None)
    if chosen is None:
        chosen = max(mine, key=lambda pack: (_common_prefix(model_id, pack[0].name), sum(file.size for file in pack)))
    for file in chosen:
        if not file.sha256 or not file.size:
            raise DownloadError(f"Hugging Face publishes no {'size' if file.sha256 else 'SHA-256'} for {file.name}, so a "
                                "download of it could not be checked")
    return Pack(revision, chosen)


def _size_text(n: int) -> str:
    return f"{n / 2**30:.1f} GiB" if n >= 2**30 else f"{n / 2**20:.1f} MiB"


def _part_path(folder: Path, name: str) -> Path:
    return folder / (name + ".part")


def _meta_path(part: Path) -> Path:
    """The sidecar recording which hash a .part file's bytes belong to."""
    return part.with_name(part.name + ".json")


def _source_url(repo: str, revision: str, name: str) -> str:
    return f"{HF_ORIGIN}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}?download=true"


def _open_new(path: Path, mode: str):
    """open(), but never through a link: what is written stays in the folder path is in."""
    return open(path, mode, opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), 0o666))


def _save_meta(part: Path, sha256: str) -> None:
    """Atomically tie the partial file to the file its bytes came from: by its hash, which a new commit of the
    repository leaves as it is when the pack did not change."""
    meta = _meta_path(part)
    tmp = meta.with_name(meta.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with _open_new(tmp, "xb") as f:
        f.write(json.dumps({"sha256": sha256}).encode() + b"\n")
    os.replace(tmp, meta)


def _drop_meta(part: Path) -> None:
    meta = _meta_path(part)
    for path in (meta, meta.with_name(meta.name + ".tmp")):
        path.unlink(missing_ok=True)


def _drop_part(part: Path) -> None:
    """Forget partial bytes and their record together."""
    part.unlink(missing_ok=True)
    _drop_meta(part)


def _discard(part: Path) -> None:
    """Drop a part's bytes without letting a cleanup failure hide the download's outcome."""
    try:
        _drop_part(part)
    except OSError:
        pass


def _kept(part: Path, file: PackFile) -> int:
    """The bytes of a partial file that can be continued: 0 when it is not one of this hash and size."""
    try:
        if part.is_symlink() or not part.is_file():
            return 0
        size = part.stat().st_size
        meta = json.loads(_meta_path(part).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return size if size <= file.size and meta == {"sha256": file.sha256} else 0


def _here(folder: Path, pack: Pack) -> int:
    """The pack's bytes that are in folder already: its files in place and the partial ones that can be continued."""
    return sum(file.size if (folder / file.name).is_file() else _kept(_part_path(folder, file.name), file)
               for file in pack.files)


def _stale_parts(folder: Path, pack: Pack) -> list[Path]:
    """The pack's partial files that cannot be continued, or lie beside the whole file: dropped before a download starts."""
    return [_part_path(folder, file.name) for file in pack.files
            if (folder / file.name).is_file() or not _kept(_part_path(folder, file.name), file)]


def _on_disk(path: Path) -> int:
    """The bytes a file takes on the disk, a link's own and not its target's; 0 when there is none."""
    try:
        st = path.lstat()
    except OSError:
        return 0
    return st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size


def _free(folder: Path) -> int:
    """The bytes free where folder is, or will be made; DownloadError when nothing can be written there."""
    where = folder
    try:
        while not where.exists() and where != where.parent:
            where = where.parent
        if not where.is_dir() or not os.access(where, os.W_OK | os.X_OK):
            raise DownloadError(f"{folder} is not writable: choose another model folder", 507)
        return shutil.disk_usage(where).free
    except OSError as e:
        raise DownloadError(f"cannot write to {folder}: {e.strerror or e}", 507) from None


def _check_space(folder: Path, pack: Pack) -> int:
    """The bytes free in folder; DownloadError when they, with what the pack's stale parts give back, do not hold the
    rest of the pack and a 64th more. It names the partial files there: after a restart nothing else does."""
    free, need, stale = _free(folder), pack.size - _here(folder, pack), _stale_parts(folder, pack)
    if free + sum(map(_on_disk, stale)) < need + (need >> 6):
        parts = ", ".join(f"{part.name} ({_size_text(_on_disk(part))})" for part in sorted(folder.glob("*.basalt.part"))
                          if part not in stale)
        raise DownloadError(f"not enough disk space in {folder}: {pack.files[0].name} needs {_size_text(need)}, "
                            f"{_size_text(free)} free" + (f"; partial downloads there: {parts}" if parts else ""), 507)
    return free


def look_up(repo: str, model_id: str, folder: Path) -> dict:
    """What a download would fetch and where it would go, for the page to ask about before it starts."""
    _free(folder)                                 # a folder that cannot be written is told before the network is asked
    pack = pick_pack(repo, model_id)
    return {"model": model_id, "file": pack.files[0].name, "size": pack.size, "revision": pack.revision,
            "dir": str(folder), "free": _check_space(folder, pack)}


def _claim(folder: Path, name: str):
    """The lock of the pack NAME in folder, held by one server process at a time. DownloadError while another has it;
    OSError when the folder takes no lock file."""
    try:
        return claim(folder / (name + ".lock"))
    except BlockingIOError:
        raise DownloadError(f"{name} is being downloaded or deleted already, by this server or another one", 409) from None


@contextlib.contextmanager
def claimed(folder: Path, name: str):
    """Keep a download from writing the pack NAME in folder meanwhile. A folder that takes no lock file takes no
    download either."""
    try:
        lock = _claim(folder, name)
    except OSError:
        lock = None
    try:
        yield
    finally:
        if lock is not None:
            release(lock)


class Manager:
    """The downloads the models page started: one at a time, each with the state the page polls."""

    def __init__(self):
        self.lock = threading.Lock()
        self.records: dict[str, dict] = {}

    def snapshot(self) -> dict:
        """model id -> its last state, what the page needs and nothing of the thread's own bookkeeping; `kept` is what a
        failed download left on the disk."""
        fields = ("state", "file", "done", "total", "speed", "error")
        with self.lock:
            return {model: {**{k: rec.get(k) for k in fields}, "kept": self._left(rec)} for model, rec in self.records.items()}

    @staticmethod
    def _left(rec: dict) -> int:
        """The bytes of the partial files a failed download left: a retry goes on from them and a cancel drops them."""
        if rec.get("state") != "failed" or rec.get("pack") is None:
            return 0
        return sum(_on_disk(_part_path(Path(rec["dir"]), file.name)) for file in rec["pack"].files)

    def busy(self) -> list[str]:
        """The models whose download is running, paused or failed with its bytes kept: a folder change would detach them."""
        with self.lock:
            return [model for model, rec in self.records.items()
                    if rec.get("state") in (*RUNNING, "paused") or self._left(rec)]

    def cancel(self, model_id: str) -> bool:
        """Stop a running download, or drop a paused one or what a failed one left: its .part goes, the bytes are given up."""
        with self.lock:
            rec = self.records.get(model_id)
            if rec is None:
                return False
            if rec.get("state") == "paused" or self._left(rec):
                self._drop(rec)
                return True
            if rec.get("state") not in RUNNING:
                return False
            rec["cancel"] = True
            return True

    def pause(self, model_id: str) -> bool:
        """Ask a running download to stop after its next chunk and keep FILE.part for a resume."""
        with self.lock:
            rec = self.records.get(model_id)
            if rec is None or rec.get("state") not in RUNNING:
                return False
            rec["paused"] = True
            return True

    def resume(self, model_id: str) -> bool:
        """Continue a paused download from its FILE.part; raises DownloadError when it cannot run now."""
        with self.lock:
            rec = self.records.get(model_id)
            if rec is None or rec.get("state") != "paused":
                return False
            if any(other.get("state") in RUNNING for other in self.records.values()):
                raise DownloadError("another pack download is running", 409)
            folder, pack = Path(rec["dir"]), rec["pack"]
            _check_space(folder, pack)
            rec["lock"] = self._claim_pack(folder, pack)
            rec.update(state="downloading", paused=False, cancel=False, speed=0, error=None)
            self._launch(model_id, rec["repo"], pack, folder)
        return True

    def start(self, model_id: str, repo: str, revision: str, target_dir, folder_lock=None) -> dict:
        """Find the pack and begin streaming it; raises DownloadError with the route's status when it cannot. `revision`
        is the commit look_up() named, so what starts is what the page asked about. `target_dir` may be a callable,
        read while `folder_lock` is held together with the record's reservation, so the folder cannot change between
        being read and being used without the lock being held across the pack lookup."""
        with (folder_lock if folder_lock is not None else contextlib.nullcontext()), self.lock:
            if any(rec.get("state") in RUNNING for rec in self.records.values()):
                raise DownloadError("another pack download is running", 409)
            folder = Path(target_dir() if callable(target_dir) else target_dir)
            prior = self.records.get(model_id) or {}       # a failed download's parts, for a cancel before the lookup answers
            self.records[model_id] = {"state": "resolving", "file": None, "done": 0, "total": None, "speed": 0,
                                      "error": None, "repo": repo, "dir": str(folder), "paused": False, "cancel": False,
                                      "pack": prior.get("pack") if prior.get("dir") == str(folder) else None, "lock": None}
        try:
            return self._begin(model_id, repo, revision, folder)
        except Exception as e:  # noqa: BLE001 - whatever it was, a record left running would hold up every later download
            with self.lock:
                rec = self.records[model_id]
                if rec["state"] in RUNNING:
                    if rec["cancel"]:
                        self._drop(rec)
                        return {"model": model_id, "file": rec["file"], "size": rec["total"], "state": "cancelled"}
                    self._settle(rec, state="failed", error=_reason(e))
            raise

    def _begin(self, model_id: str, repo: str, revision: str, folder: Path) -> dict:
        """The rest of start() once the record is reserved."""
        pack = pick_pack(repo, model_id)
        if pack.revision != revision:
            raise DownloadError(f"{repo} changed since its size was shown: look again", 409)
        name = pack.files[0].name
        started = {"model": model_id, "file": name, "size": pack.size}
        self._update(model_id, file=name, total=pack.size, pack=pack)
        if self._cancel_started(model_id):
            return {**started, "state": "cancelled"}
        _check_space(folder, pack)
        self._update(model_id, lock=self._claim_pack(folder, pack))
        self._update(model_id, done=_here(folder, pack))
        if all((folder / file.name).is_file() for file in pack.files):
            self._end(model_id, state="done")
            raise DownloadError(f"{name} is already here", 409)
        with self.lock:
            rec = self.records[model_id]
            if rec["cancel"]:
                self._drop(rec)
                return {**started, "state": "cancelled"}
            if rec["paused"]:
                self._settle(rec, state="paused")
                return {**started, "state": "paused"}
            rec["state"] = "downloading"
            self._launch(model_id, repo, pack, folder)
        return started

    def _launch(self, model_id: str, repo: str, pack: Pack, folder: Path) -> None:
        threading.Thread(target=self._run, args=(model_id, repo, pack, folder), name=f"pack-download-{model_id}",
                         daemon=True).start()

    @staticmethod
    def _claim_pack(folder: Path, pack: Pack):
        """The pack's lock, its stale parts dropped: their space is counted as free."""
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise DownloadError(f"cannot write to {folder}: {e.strerror or e}", 507) from None
        try:
            lock = _claim(folder, pack.files[0].name)
        except OSError as e:
            raise DownloadError(f"{folder} takes no lock file, which a download needs: {e.strerror or e}", 507) from None
        for part in _stale_parts(folder, pack):
            _discard(part)
        return lock

    def _update(self, model_id: str, **fields) -> None:
        with self.lock:
            rec = self.records.get(model_id)
            if rec is not None:
                rec.update(fields)

    @staticmethod
    def _settle(rec: dict, **fields) -> None:
        """Give the pack's files back to other servers and record how the download ended. The caller holds self.lock, so
        nobody sees the end before the files are free."""
        if rec.get("lock") is not None:
            release(rec["lock"])
        rec.update(fields, lock=None, speed=0)

    def _end(self, model_id: str, **fields) -> None:
        with self.lock:
            self._settle(self.records[model_id], **fields)

    def _drop(self, rec: dict) -> None:
        """End a download as cancelled and drop its partial files, unless another server writes them now. The caller
        holds self.lock."""
        folder, pack = Path(rec["dir"]), rec.get("pack")
        if pack is not None and rec.get("lock") is None:
            try:
                rec["lock"] = self._claim_pack(folder, pack)
            except DownloadError:
                pack = None
        for file in pack.files if pack is not None else ():
            _discard(_part_path(folder, file.name))
        self._settle(rec, state="cancelled")

    def _cancel_started(self, model_id: str) -> bool:
        """True when the download was cancelled while the pack was still being looked up: the record becomes
        cancelled and its parts go, even when a pause landed in the same window."""
        with self.lock:
            rec = self.records.get(model_id)
            if rec is None or not rec.get("cancel"):
                return False
            self._drop(rec)
        return True

    def _check_stop(self, model_id: str) -> None:
        with self.lock:
            self._stopped(self.records[model_id])

    @staticmethod
    def _stopped(rec: dict) -> None:
        if rec["cancel"]:
            raise _Cancelled()
        if rec["paused"]:
            raise _Paused()

    def _run(self, model_id: str, repo: str, pack: Pack, folder: Path) -> None:
        """Stream every part of the pack into its .part, then promote them all: a pack in parts is whole or it is
        not there, so the page never lists a part as a pack."""
        done = 0
        promote: list[str] = []
        first = pack.files[0].name
        try:
            for file in pack.files:
                if (folder / file.name).is_file():
                    # a part already in place (promoted before a stop): nothing to fetch
                    if self._hash(model_id, folder / file.name, done).hexdigest() != file.sha256:
                        raise DownloadError(f"{folder / file.name} is not the file Hugging Face publishes: move it away first")
                else:
                    self._fetch_part(model_id, repo, pack.revision, file, folder, done)
                    promote.append(file.name)
                done += file.size
            # the stop check, the promotion and the done state hold the lock: a cancel or pause that arrives
            # during the promotion is either seen here (honoured) or rejected once the pack is done, never dropped
            with self.lock:
                rec = self.records[model_id]
                self._stopped(rec)
                # the first part lands last, so a crash mid-promotion never leaves the catalog a first part whose rest
                # is still a .part
                for name in sorted(promote, key=lambda name: name == first):
                    if (folder / name).exists():
                        raise DownloadError(f"{folder / name} appeared during the download")
                    os.replace(_part_path(folder, name), folder / name)
                    _drop_meta(_part_path(folder, name))
                self._settle(rec, state="done", done=done)
            print(f"[server] {first} downloaded to {folder}, its SHA-256 matches {repo} at {pack.revision[:12]}", flush=True)
        except Exception as e:  # noqa: BLE001 - any failure is the page's to show; the parts stay for a resume
            with self.lock:
                rec = self.records[model_id]
                if rec["cancel"]:                 # also one that came after the pause or the failure: it was accepted
                    self._drop(rec)
                elif isinstance(e, _Paused):
                    self._settle(rec, state="paused")
                else:
                    self._settle(rec, state="failed", error=_reason(e))

    def _hash(self, model_id: str, path: Path, base: int):
        """The SHA-256 so far of a file's bytes, the progress counting the parts before it as `base`."""
        digest, done = hashlib.sha256(), 0
        self._update(model_id, state="verifying", done=base, speed=0)
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                self._check_stop(model_id)
                digest.update(chunk)
                done += len(chunk)
                self._update(model_id, done=base + done)
        return digest

    def _open_source(self, url: str, offset: int, size: int):
        """(the answer, where its bytes start): the rest of the file from offset, or all of it where the origin sends
        no such range."""
        request = urllib.request.Request(url, headers=_headers())
        if offset:
            request.add_header("Range", f"bytes={offset}-")
        try:
            response = _OPENER.open(request, timeout=60)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 416 and offset:
                return self._open_source(url, 0, size)
            raise
        start, total = 0, response.headers.get("Content-Length")
        if response.status == 206:
            match = _CONTENT_RANGE.match(response.headers.get("Content-Range") or "")
            start, total = (int(match[1]), match[2]) if match else (-1, None)
        if start not in (0, offset) or (total or "*") not in ("*", str(size)):
            response.close()
            raise DownloadError(f"the origin announced {total} bytes from byte {start} but the listing says {size}")
        return response, start

    def _fetch_part(self, model_id: str, repo: str, revision: str, file: PackFile, folder: Path, base: int) -> None:
        """Stream one part into its .part, continuing the bytes an earlier run left there, until it is whole and its
        hash is the one the listing gives; the progress counts the parts before it as `base`."""
        part, url = _part_path(folder, file.name), _source_url(repo, revision, file.name)
        self._check_stop(model_id)
        done, digest = _kept(part, file), hashlib.sha256()
        if done:
            digest = self._hash(model_id, part, base)
        self._update(model_id, state="downloading", done=base + done)
        if done < file.size:
            response, start = self._open_source(url, done, file.size)
            with response:
                if start != done or not done:
                    done, digest = 0, hashlib.sha256()
                    _drop_part(part)
                    _save_meta(part, file.sha256)
                with _open_new(part, "ab") as f:
                    self._stream(model_id, response, f, digest, done, file.size, base)
        if digest.hexdigest() != file.sha256:
            _discard(part)
            raise DownloadError(f"{file.name} does not match the SHA-256 Hugging Face publishes for it, so it was dropped")

    def _stream(self, model_id: str, response, f, digest, done: int, size: int, base: int) -> None:
        recent = [(time.monotonic(), done)]
        while True:
            self._check_stop(model_id)
            chunk = response.read(CHUNK)
            if not chunk:
                break
            if done + len(chunk) > size:
                raise DownloadError(f"the origin sent more than the {size} bytes the listing says")
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            now = time.monotonic()
            recent.append((now, done))
            while len(recent) > 2 and now - recent[1][0] > SPEED_WINDOW_S:
                recent.pop(0)
            span = now - recent[0][0]
            self._update(model_id, done=base + done, speed=int((done - recent[0][1]) / span) if span > 0.2 else 0)
        if done != size:
            raise DownloadError(f"the download ended at {done} of {size} bytes")
        f.flush()
        os.fsync(f.fileno())


_MANAGER_LOCK = threading.Lock()      # guards first use for Shared objects without a lock of their own


def lock_for(shared):
    """The lock a folder change and a download's start hold together: whichever takes it first finishes its decision
    (the folder saved, or the download reserved in the folder it read) before the other reads the state."""
    return getattr(shared, "pack_downloads_lock", _MANAGER_LOCK)


def manager_for(shared) -> Manager:
    """The server's one manager, created once even when the page's first requests arrive together."""
    with lock_for(shared):
        manager = getattr(shared, "pack_downloads", None)
        if manager is None:
            manager = Manager()
            shared.pack_downloads = manager
        return manager
