#!/usr/bin/env python3
"""Dev side of ``observation_export.py``: store one snapshot from A1, or refuse it.

This is the forced command of the only key the receiving account accepts, so whatever the sender asks for, this runs
instead: it reads standard input, checks it and replaces ONE file, whose path is fixed in ``authorized_keys``.  It is
standalone on purpose (standard library, no import from this repo) and runs without any privilege.

It does not rely on a well-behaved sender: only one transfer runs at a time (a lock held from before the first byte is read
until the file is in place, so an older snapshot can never land on a newer one), and a transfer that is not finished in
``DEADLINE`` seconds, too large or too costly to parse is dropped.

    observation_receive.py <destination file>  < message
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import resource
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

SCHEMA = "observation-snapshot/v1"
MAX_BYTES = 16 * 1024 * 1024                   # a real one is about 0.3 MB
MAX_MEMORY = 256 * 1024 * 1024
DEADLINE = 60                                 # seconds, from start to stored
MAX_GAP = timedelta(minutes=10)               # generated_at to now, either way: clock difference and delivery together
_HEADER = re.compile(rb"observation-snapshot/v1 ([0-9a-f]{64}) (\d{1,9})\n")


class Refused(ValueError):
    pass


def _generated_at(body: bytes) -> datetime:
    try:
        data = json.loads(body)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise Refused("not a snapshot")
        moment = datetime.fromisoformat(data["generated_at"])
    except Refused:
        raise
    except (ValueError, KeyError, TypeError, RecursionError, MemoryError, OverflowError) as exc:
        raise Refused(f"unreadable snapshot ({type(exc).__name__})") from None
    if moment.tzinfo is None:
        raise Refused("generated_at has no time zone")
    return moment


def _expired(signum, frame):
    raise Refused(f"not finished within {DEADLINE} seconds")


def receive(stream: BinaryIO, destination: Path, now: datetime | None = None) -> datetime:
    folder = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another transfer is running") from None
        return _receive_locked(stream, destination, now)
    finally:
        os.close(folder)                      # releases the lock


def _receive_locked(stream: BinaryIO, destination: Path, now: datetime | None) -> datetime:
    header = _HEADER.fullmatch(stream.readline(200))
    if not header:
        raise Refused("bad header")
    digest, length = header.group(1).decode("ascii"), int(header.group(2))
    if length > MAX_BYTES:
        raise Refused("too large")
    body = stream.read(length + 1)
    if len(body) != length or hashlib.sha256(body).hexdigest() != digest:
        raise Refused("cut short or altered")
    moment = _generated_at(body)
    if abs((now or datetime.now(timezone.utc)) - moment) > MAX_GAP:
        raise Refused("generated_at is not close to this host's clock")
    try:
        stored = _generated_at(destination.read_bytes())
    except (OSError, Refused):
        stored = None                         # nothing (usable) there yet
    if stored is not None and moment < stored:
        raise Refused("older than the stored snapshot")
    temporary = destination.with_name(destination.name + ".incoming")    # one fixed name: a killed run leaves no pile
    with open(temporary, "wb") as handle:
        os.fchmod(handle.fileno(), 0o640)
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, destination)
    return moment


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: observation_receive.py <destination file>", file=sys.stderr)
        return 2
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    signal.signal(signal.SIGALRM, _expired)
    signal.alarm(DEADLINE)
    try:
        moment = receive(sys.stdin.buffer, Path(args[0]))
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, MemoryError) as exc:
        print(f"not stored: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"stored: {moment.isoformat()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
