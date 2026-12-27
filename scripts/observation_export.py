#!/usr/bin/env python3
"""A1 side of the observation watcher: collect the fixed list of things it reads here and push them to the dev host.

The watcher (``observation_watch.py``) runs on the dev host.  It holds no way into A1: this script runs ON A1 (systemd
timer, a few minutes before each watcher run), reads exactly ``A1_PATHS``, ``A1_JOURNALS`` and ``A1_CLONES`` of
``observation_watch`` and sends one JSON document over ssh to a dev account whose key can only run
``observation_receive.py``.  Nothing on A1 is written.

Each entry says what happened to it -- ``ok`` (with the text), ``missing`` or ``error`` -- so "the file is not there" and "it
could not be read" stay different things on the other side.

    python3 observation_export.py push            # collect and send (OBSERVATION_PUSH_TARGET / _KEY / _KNOWN_HOSTS)
    python3 observation_export.py print           # collect and print the summary only: no text, nothing sent
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import observation_watch as ow  # noqa: E402  (installed next to this file)

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_JOURNAL_KEPT_BYTES = 4 * 1024 * 1024
JOURNAL_TIMEOUT = 120
#: every line of ``git ls-tree -r``: files and links (blob) and submodules (commit)
_TREE_LINE = re.compile(r"^\d{6} (?:blob|commit) [0-9a-f]{40}\t.+$")


def _ok(text: str) -> dict[str, str]:
    return {"state": "ok", "text": text}


def _error(exc: object) -> dict[str, str]:
    return {"state": "error", "error": str(exc)[:200]}


def read_file(path: str) -> dict[str, str]:
    """``_read_once``, again when the file was replaced between opening and looking (the strategies write a new file and
    rename it over the old one)."""
    for _ in range(3):
        entry = _read_once(path)
        if entry is not None:
            return entry
    return _error(f"{path}: kept being replaced while it was read")


def _read_once(path: str) -> dict[str, str] | None:
    """One whitelisted file.  This runs as root over directories that the strategies' own accounts can write, so the file
    actually opened must be a regular file AT that path: a link planted anywhere along it is refused, never followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {"state": "missing"}
    except OSError as exc:
        return _error(f"{path}: {exc.strerror}")
    try:
        opened = os.readlink(f"/proc/self/fd/{fd}")
        if opened == path + " (deleted)":
            return None
        if opened != path:
            return _error(f"{path}: is reached through a link")
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return _error(f"{path}: not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        return _error(f"{path}: {exc.strerror}")
    finally:
        os.close(fd)
    if len(raw) > MAX_FILE_BYTES:
        return _error(f"{path}: larger than {MAX_FILE_BYTES} bytes")
    try:
        return _ok(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return _error(f"{path}: not UTF-8")


def read_journal(unit: str, since_utc: str) -> dict[str, str]:
    """The lines of one unit's journal the checks look at (``ow.journal_line_matters``); the rest -- tens of MB of quiet
    polls -- stays here."""
    argv = ["journalctl", "-u", unit, "--since", since_utc + " UTC", "--utc", "--no-pager", "-q"]
    kept: list[str] = []
    size = 0
    try:
        with subprocess.Popen(["timeout", str(JOURNAL_TIMEOUT), *argv], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace") as process:
            for line in process.stdout:
                if ow.journal_line_matters(line):
                    kept.append(line.rstrip("\n"))
                    size += len(line.encode("utf-8"))
                    if size > MAX_JOURNAL_KEPT_BYTES:
                        process.kill()
                        return _error(f"{unit}: more than {MAX_JOURNAL_KEPT_BYTES} bytes of lines to send")
    except OSError as exc:
        return _error(f"{unit}: {type(exc).__name__}")
    if process.returncode != 0:
        return _error(f"{unit}: journalctl exit {process.returncode}")
    return _ok("\n".join(kept))


def read_clone(directory: str) -> dict[str, str]:
    """The commit a deploy clone is at and the files of THAT commit (both from one commit, so they cannot disagree)."""
    def git(*words: str) -> str:
        done = subprocess.run(["git", "-c", f"safe.directory={directory}", "-C", directory, *words],
                              capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise RuntimeError(f"{directory}: git {words[0]} exit {done.returncode}: {done.stderr.strip()[:100]}")
        return done.stdout
    try:
        head = git("rev-parse", "HEAD").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            raise RuntimeError(f"{directory}: unexpected rev-parse output")
        tree = git("ls-tree", "-r", head)
        if not tree.strip() or any(not _TREE_LINE.match(line) for line in tree.splitlines()):
            raise RuntimeError(f"{directory}: unexpected ls-tree output")
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired, RuntimeError) as exc:
        return _error(exc)
    return {"state": "ok", "head": head, "text": tree}


def collect(now: datetime | None = None, *, file: Callable[[str], dict[str, str]] = read_file,
            journal: Callable[[str, str], dict[str, str]] = read_journal,
            clone: Callable[[str], dict[str, str]] = read_clone) -> dict[str, Any]:
    # the time is taken BEFORE reading: the watcher's age limit then never calls anything newer than it is
    started = now or datetime.now(timezone.utc)
    return {"schema": ow.SNAPSHOT_SCHEMA, "generated_at": started.isoformat(timespec="seconds"),
            "files": {path: file(path) for path in sorted(ow.A1_PATHS)},
            "journals": {ow.journal_key(unit, since): journal(unit, since) for unit, since in sorted(ow.A1_JOURNALS)},
            "clones": {directory: clone(directory) for directory in sorted(set(ow.A1_CLONES.values()))}}


def pack(snapshot: dict[str, Any]) -> bytes:
    """``<schema> <sha256> <length>\\n`` and the JSON: the receiver refuses anything cut short or altered."""
    body = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return f"{ow.SNAPSHOT_SCHEMA} {hashlib.sha256(body).hexdigest()} {len(body)}\n".encode("ascii") + body


def push(message: bytes) -> int:
    try:
        target, key, known = (os.environ[name] for name in ("OBSERVATION_PUSH_TARGET", "OBSERVATION_PUSH_KEY", "OBSERVATION_PUSH_KNOWN_HOSTS"))
    except KeyError as exc:
        print(f"not configured: {exc.args[0]}", file=sys.stderr)
        return 2
    argv = ["ssh", "-F", "/dev/null", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}", "-T", target]
    try:
        done = subprocess.run(argv, input=message, capture_output=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"push failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    if done.returncode != 0:
        print(f"push failed: exit {done.returncode}: {done.stderr.decode('utf-8', 'replace').strip()[:300]}", file=sys.stderr)
        return 1
    return 0


def summary(snapshot: dict[str, Any]) -> str:
    """What was collected, without any of the contents (the A1 journal keeps this)."""
    lines = []
    for section in ("files", "journals", "clones"):
        for name, entry in snapshot[section].items():
            detail = f"{len(entry['text'])} chars" if entry["state"] == "ok" else entry.get("error", "")
            lines.append(f"{section} {name}: {entry['state']} {detail}".rstrip())
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    command = (sys.argv[1:] if argv is None else argv) or ["print"]
    if command not in (["push"], ["print"]):
        print("usage: observation_export.py push|print", file=sys.stderr)
        return 2
    snapshot = collect()
    print(summary(snapshot))
    return push(pack(snapshot)) if command == ["push"] else 0


if __name__ == "__main__":
    sys.exit(main())
