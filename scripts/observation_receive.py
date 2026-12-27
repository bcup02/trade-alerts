#!/usr/bin/env python3
"""Dev side of ``observation_export.py``: store one snapshot from A1, or refuse it.

This is the forced command of the only key the receiving account accepts, so whatever the sender asks for, this runs
instead: it reads standard input, checks it and replaces ONE file, whose path is fixed in ``authorized_keys``.  It is
standalone on purpose (standard library, no import from this repo) and runs without any privilege.

    observation_receive.py <destination file>  < message
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

SCHEMA = "observation-snapshot/v1"
MAX_BYTES = 64 * 1024 * 1024
MAX_AHEAD = timedelta(minutes=5)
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
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise Refused(f"unreadable snapshot ({type(exc).__name__})") from None
    if moment.tzinfo is None:
        raise Refused("generated_at has no time zone")
    return moment


def receive(stream: BinaryIO, destination: Path, now: datetime | None = None) -> datetime:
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
    if moment > (now or datetime.now(timezone.utc)) + MAX_AHEAD:
        raise Refused("generated in the future")
    try:
        stored = _generated_at(destination.read_bytes())
    except (OSError, Refused):
        stored = None                    # nothing (usable) there yet
    if stored is not None and moment < stored:
        raise Refused("older than the stored snapshot")
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".incoming-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, destination)
    except BaseException:
        os.unlink(temporary)
        raise
    return moment


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: observation_receive.py <destination file>", file=sys.stderr)
        return 2
    try:
        moment = receive(sys.stdin.buffer, Path(args[0]))
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"not stored: {exc.strerror}", file=sys.stderr)
        return 1
    print(f"stored: {moment.isoformat()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
