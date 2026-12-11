"""Locked, append-only JSONL files: the fleet event log, the error-request queue
and the Google projection outbox.

Every writer of these files goes through ``append_line``, which holds an
exclusive ``flock`` on the file itself for the whole write and ``fsync``.  A
reader takes a shared ``flock`` on the same file.  So a final line with no
newline is never "someone is still writing it": it is what an earlier write
left when it stopped half way -- the process was killed, the disk filled up,
``fsync`` failed.  That writer never returned success, so the fragment is not
an event anybody was told about.

Before this module, such a fragment broke the file for good: the next append
landed on the same line and turned a real record into garbage, and every read
raised ``malformed JSON`` from then on, so the strategy's ops export (and with
it every notification) or its Google sheet queue stopped until a person edited
the file by hand.  Now:

  * ``append_line`` repairs the tail before it writes, inside the same lock.  A
    tail that is one complete JSON object only missing its newline (the write
    stopped right before the ``\\n``) is kept and given the newline -- it is a
    whole record, and keeping it errs toward a duplicate rather than a loss.
    Anything else is copied byte for byte to ``<name>.torn.jsonl`` next to the
    file (fsynced first, so the evidence survives) and only then cut off.  If
    that copy cannot be written, nothing is cut and the append fails.  The
    evidence file gets the same care: a half line an interrupted copy left in
    it is cut before the next copy (the bytes it held are still in the main
    file, since nothing was cut), so every line of it stays one JSON object.
  * A write that raises part way is truncated back to the size before it,
    still inside the lock.  A process killed mid-write cannot do that; the next
    append repairs what it left.
  * ``read_objects`` skips a final line that has no newline and is not a JSON
    object (the fragment no append has repaired yet), and keeps one that is.
    A bad line anywhere else -- one that ends in a newline -- still raises: that
    is real damage, and an audit that silently dropped it would read as
    complete.

Only files whose every writer takes this lock may use it: cutting a tail is
safe only because no one else can be part way through a write.  The strategy
ledgers do not qualify (their own writers take no lock; see
``atomic_ledger_append``).
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

TORN_SUFFIX = ".torn.jsonl"
TORN_KIND = "jsonl_torn_tail_v1"
_CHUNK = 65536


def _pread_all(fd: int, length: int, offset: int) -> bytes:
    parts: list[bytes] = []
    while length > 0:
        chunk = os.pread(fd, length, offset)
        if not chunk:
            break
        parts.append(chunk)
        length -= len(chunk)
        offset += len(chunk)
    return b"".join(parts)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _line_start(fd: int, size: int) -> int:
    """Offset just past the last newline before ``size`` (0 when there is none)."""
    end = size
    while end > 0:
        start = max(0, end - _CHUNK)
        index = _pread_all(fd, end - start, start).rfind(b"\n")
        if index >= 0:
            return start + index + 1
        end = start
    return 0


def _as_object(raw: bytes) -> dict[str, Any] | None:
    """The JSON object ``raw`` holds, or None when it is not exactly one."""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _quarantine(target: Path, fragment: bytes, offset: int) -> None:
    """Copy ``fragment`` to ``<name>.torn.jsonl`` as one whole, fsynced line.  Called only under the main file's
    exclusive lock, which is therefore also this evidence file's lock (nothing else writes it).

    The evidence file can itself be left with a half line, by an earlier quarantine that stopped part way.  That
    earlier attempt raised before anything was cut, so the bytes it was copying are still in the main file and are
    copied again now: its half line holds nothing that exists only there, and it is cut off first so the new line
    starts on a line of its own.  A write that fails part way is cut back the same way as in ``append_line``."""
    record = {
        "kind": TORN_KIND,
        "quarantined_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "file": target.name,
        "offset": offset,
        "length": len(fragment),
        "fragment_b64": base64.b64encode(fragment).decode("ascii"),
    }
    line = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    keep = target.with_name(target.name + TORN_SUFFIX)
    fd = os.open(keep, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o666)
    try:
        size = os.fstat(fd).st_size
        if size and _pread_all(fd, 1, size - 1) != b"\n":
            size = _line_start(fd, size)
            os.ftruncate(fd, size)
        try:
            _write_all(fd, line)
            os.fsync(fd)
        except BaseException:
            try:
                os.ftruncate(fd, size)
                os.fsync(fd)
            except OSError:
                pass                          # the next quarantine cuts it instead
            raise
    finally:
        os.close(fd)
    _fsync_dir(target.parent)


def _repair_tail(fd: int, target: Path) -> None:
    """Make the file end in a newline again; the caller holds the exclusive lock."""
    size = os.fstat(fd).st_size
    if size == 0 or _pread_all(fd, 1, size - 1) == b"\n":
        return
    start = _line_start(fd, size)
    fragment = _pread_all(fd, size - start, start)
    if _as_object(fragment) is not None:
        _write_all(fd, b"\n")                 # a whole record that only lost its newline
        os.fsync(fd)
        return
    _quarantine(target, fragment, start)      # raises (and cuts nothing) if the evidence cannot be kept
    os.ftruncate(fd, start)
    os.fsync(fd)


def append_line(path: str | Path, line: str, *, lock: Callable[[int], None]) -> None:
    """Append one line (exactly one trailing newline, none inside) under ``lock(fd)``, an exclusive
    ``flock`` taken by the caller's rule (blocking or bounded), then fsync."""
    data = line.encode("utf-8")
    if not data.endswith(b"\n") or data.count(b"\n") != 1:
        raise ValueError("a JSONL record must be one line ending in a newline")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o666)
    try:
        lock(fd)
        try:
            _repair_tail(fd, target)
            before = os.fstat(fd).st_size
            try:
                _write_all(fd, data)
                os.fsync(fd)
            except BaseException:
                try:
                    os.ftruncate(fd, before)
                    os.fsync(fd)
                except OSError:
                    pass                      # the next append repairs the tail instead
                raise
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def read_objects(path: str | Path, *, error: type[Exception], label: str) -> list[dict[str, Any]]:
    """Every JSON object in the file in order, or ``[]`` when it does not exist (see the module notes
    for the one line that is skipped).  ``error`` is raised as ``<label> contains malformed JSON at line
    N`` / ``<label> record at line N is not an object``."""
    target = Path(path)
    try:
        fd = os.open(target, os.O_RDONLY | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        try:
            data = _pread_all(fd, os.fstat(fd).st_size, 0)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    lines = data.split(b"\n")
    tail = lines.pop()                        # b"" when the file ends in a newline
    records: list[dict[str, Any]] = []
    for line_number, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise error(f"{label} contains malformed JSON at line {line_number}") from exc
        if not isinstance(value, dict):
            raise error(f"{label} record at line {line_number} is not an object")
        records.append(value)
    if tail.strip():
        kept = _as_object(tail)
        if kept is not None:
            records.append(kept)
    return records
