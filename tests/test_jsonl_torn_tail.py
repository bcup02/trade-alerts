"""3.6c-6: a JSONL file whose last write stopped half way keeps working.

Before: the next append landed on the fragment's line (losing a real record) and every read raised from then on, so
the ops export -- every notification of that strategy -- or the Google projection queue stayed stuck until a person
edited the file.  Now the append repairs the tail inside its lock and keeps the fragment as evidence, a failed write
is cut back, and the reader skips only an unterminated last line that is not a JSON object.
"""
import base64
import json
from datetime import datetime, timezone

import pytest

from trade_alerts import _jsonl
from trade_alerts.error_request_queue import open_error_request, outstanding_error_requests
from trade_alerts.fleet_event_log import FleetEventLogError, append_fleet_event, read_fleet_events, read_jsonl
from trade_alerts.ops_export import build_ops_export
from trade_alerts.projection_outbox import _append_locked, _read_records

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)


def _torn(path):
    return path.with_name(path.name + _jsonl.TORN_SUFFIX)


def _kept(path):
    return [json.loads(line) for line in _torn(path).read_text(encoding="utf-8").splitlines()]


def _event(path, code="TRADE_EXIT", **extra):
    return append_fleet_event(path, project="seykota", code=code, recorded_at="2026-12-11T02:00:00Z", **extra)


def test_an_unterminated_fragment_is_skipped_by_the_reader_and_cut_off_by_the_next_append(tmp_path):
    log = tmp_path / "fleet_event_log.jsonl"
    first = _event(log)
    whole = log.read_bytes()
    fragment = b'{"code":"TRADE_EXI'
    with log.open("ab") as handle:
        handle.write(fragment)

    assert read_fleet_events(log) == [first]                       # was: FleetEventLogError for ever
    assert not _torn(log).exists()                                  # reading never writes

    second = _event(log, code="TRADE_ENTRY")
    assert read_fleet_events(log) == [first, second]
    lines = log.read_bytes().split(b"\n")
    assert log.read_bytes().startswith(whole) and lines[-1] == b"" and len(lines) == 3   # the fragment is gone
    assert json.loads(lines[1])["event_id"] == second["event_id"]
    [kept] = _kept(log)
    assert kept["kind"] == _jsonl.TORN_KIND and kept["file"] == log.name
    assert (kept["offset"], kept["length"]) == (len(whole), len(fragment))
    assert base64.b64decode(kept["fragment_b64"]) == fragment      # the evidence is the exact bytes


def test_a_fragment_cut_inside_a_multibyte_character_is_handled_the_same_way(tmp_path):
    log = tmp_path / "log.jsonl"
    first = _event(log, summary="單筆")
    fragment = '{"summary":"單'.encode("utf-8")[:-1]                  # not valid UTF-8 any more
    with log.open("ab") as handle:
        handle.write(fragment)
    assert read_fleet_events(log) == [first]
    second = _event(log)
    assert read_fleet_events(log) == [first, second]
    assert base64.b64decode(_kept(log)[0]["fragment_b64"]) == fragment


def test_a_whole_record_that_only_lost_its_newline_is_kept_not_quarantined(tmp_path):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    second = _event(log, code="TRADE_ENTRY")
    log.write_bytes(log.read_bytes()[:-1])                          # the write stopped right before the newline
    assert read_fleet_events(log) == [first, second]
    third = _event(log, code="TRADE_ADD")
    assert read_fleet_events(log) == [first, second, third]
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3
    assert not _torn(log).exists()


def test_a_file_that_is_only_a_fragment_starts_over_from_empty(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_bytes(b'{"kind":"fleet_ev')
    assert read_fleet_events(log) == []
    only = _event(log)
    assert read_fleet_events(log) == [only]
    assert _kept(log)[0]["offset"] == 0


def test_a_fragment_longer_than_one_read_chunk_is_found_and_kept_whole(tmp_path):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    fragment = b'{"summary":"' + b"x" * (3 * 65536 + 17)
    with log.open("ab") as handle:
        handle.write(fragment)
    second = _event(log, code="TRADE_ENTRY")
    assert read_fleet_events(log) == [first, second]
    assert base64.b64decode(_kept(log)[0]["fragment_b64"]) == fragment


def test_a_bad_line_that_ends_in_a_newline_is_still_damage_and_still_raises(tmp_path):
    log = tmp_path / "log.jsonl"
    _event(log)
    with log.open("ab") as handle:
        handle.write(b"{not json\n")
    with pytest.raises(FleetEventLogError, match="malformed JSON at line 2"):
        read_fleet_events(log)
    _event(log)                                                     # the append does not touch complete lines
    with pytest.raises(FleetEventLogError, match="malformed JSON at line 2"):
        read_jsonl(log)
    assert not _torn(log).exists()


def test_an_unterminated_line_that_is_valid_json_but_not_an_object_is_also_a_fragment(tmp_path):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    with log.open("ab") as handle:
        handle.write(b"12")
    assert read_fleet_events(log) == [first]
    _event(log)
    assert base64.b64decode(_kept(log)[0]["fragment_b64"]) == b"12"


def test_if_the_fragment_cannot_be_kept_nothing_is_cut_and_the_append_fails(tmp_path):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    with log.open("ab") as handle:
        handle.write(b'{"partial')
    before = log.read_bytes()
    _torn(log).mkdir()                                              # the evidence file cannot be written
    with pytest.raises(OSError):
        _event(log, code="TRADE_ENTRY")
    assert log.read_bytes() == before                               # no evidence, no cut
    assert read_fleet_events(log) == [first]


def test_a_write_that_fails_part_way_is_cut_back_to_where_it_started(tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    before = log.read_bytes()
    real = _jsonl._write_all

    def half_then_full_disk(fd, data):
        real(fd, data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_jsonl, "_write_all", half_then_full_disk)
    with pytest.raises(OSError, match="No space"):
        _event(log, code="TRADE_ENTRY")
    monkeypatch.undo()
    assert log.read_bytes() == before
    second = _event(log, code="TRADE_ADD")
    assert read_fleet_events(log) == [first, second]
    assert not _torn(log).exists()


def test_a_failed_fsync_also_cuts_the_line_back(tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    before = log.read_bytes()
    real_fsync, calls = _jsonl.os.fsync, []

    def fsync_fails_once(fd):
        calls.append(fd)
        if len(calls) == 1:
            raise OSError(5, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(_jsonl.os, "fsync", fsync_fails_once)
    with pytest.raises(OSError, match="Input/output"):
        _event(log, code="TRADE_ENTRY")
    monkeypatch.undo()
    assert log.read_bytes() == before and read_fleet_events(log) == [first]


def test_the_ops_export_still_builds_with_a_fragment_at_the_end_of_the_event_log(tmp_path):
    """The user-facing harm: one interrupted write used to stop every notification of that strategy."""
    log, queue = tmp_path / "fleet_event_log.jsonl", tmp_path / "error_requests.jsonl"
    event = append_fleet_event(log, project="mycrypto", code="PROTECTION_PLACEMENT_REJECTED", risk_tier="R3",
                               recorded_at="2026-12-11T02:00:00Z")
    with log.open("ab") as handle:
        handle.write(b'{"code":"PROTECTION_PLA')
    [notice] = build_ops_export(log, queue, project="mycrypto", now=NOW)["notices"]
    assert notice["event_id"] == event["event_id"]


def test_the_error_request_queue_recovers_the_same_way(tmp_path):
    queue = tmp_path / "error_requests.jsonl"
    queue.write_bytes(b'{"kind":"error_request_v1","req')
    assert outstanding_error_requests(queue) == []
    request = open_error_request(queue, project="mycrypto", code="UNRECORDED_FILL_UNRESOLVED", risk_tier="R3",
                                 evidence={"order_id": "1"}, summary="s")
    assert [r["request_id"] for r in outstanding_error_requests(queue)] == [request["request_id"]]
    assert _kept(queue)[0]["offset"] == 0


def test_the_google_projection_outbox_recovers_the_same_way(tmp_path):
    outbox = tmp_path / "google_projection_outbox.jsonl"
    _append_locked(outbox, {"kind": "projection_dispatch_v1", "n": 1})
    with outbox.open("ab") as handle:
        handle.write(b'{"kind":"projection_int')
    assert _read_records(outbox) == [{"kind": "projection_dispatch_v1", "n": 1}]
    _append_locked(outbox, {"kind": "projection_dispatch_v1", "n": 2})
    assert [r["n"] for r in _read_records(outbox)] == [1, 2]
    assert _kept(outbox)[0]["file"] == outbox.name
    with outbox.open("ab") as handle:
        handle.write(b"{bad}\n")
    with pytest.raises(ValueError, match="projection outbox contains malformed JSON at line 3"):
        _read_records(outbox)


def test_a_record_with_a_newline_inside_is_refused_before_anything_is_written(tmp_path):
    with pytest.raises(ValueError, match="one line"):
        _jsonl.append_line(tmp_path / "x.jsonl", '{"a":1}\n{"b":2}\n', lock=lambda fd: None)
    assert not (tmp_path / "x.jsonl").exists()


def _slow_writer(path, line, ready, pause):
    """A writer in another process that is part way through its line while holding the lock."""
    import fcntl
    import os
    import time
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.write(fd, line[:10])
    ready.set()
    time.sleep(pause)
    os.write(fd, line[10:])
    os.fsync(fd)
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def test_a_read_waits_for_a_line_another_process_is_still_writing(tmp_path):
    """The reader side; the appender side is tested on its own below."""
    import multiprocessing
    import time
    log = tmp_path / "log.jsonl"
    first = _event(log)
    other = json.loads(log.read_text(encoding="utf-8"))
    other["event_id"], other["code"] = "slow-writer", "TRADE_ENTRY"
    line = (json.dumps(other, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    child = context.Process(target=_slow_writer, args=(str(log), line, ready, 0.5))
    child.start()
    try:
        assert ready.wait(10)
        started = time.monotonic()
        assert [e["event_id"] for e in read_fleet_events(log)] == [first["event_id"], "slow-writer"]   # waited
        third = _event(log, code="TRADE_ADD")
        assert time.monotonic() - started >= 0.3
    finally:
        child.join(10)
    assert child.exitcode == 0
    assert [e["event_id"] for e in read_fleet_events(log)] == [first["event_id"], "slow-writer", third["event_id"]]
    assert not _torn(log).exists()


# --- review round 1 (BLOCK-01): the evidence file is protected the same way ------------------------------------------

def _all_evidence_parses(path):
    lines = _torn(path).read_bytes().split(b"\n")
    assert lines[-1] == b""                                         # ends in a newline
    return [json.loads(line) for line in lines[:-1]]                # every line is one whole JSON object


def test_a_copy_to_the_evidence_file_that_fails_part_way_is_cut_back_and_the_retry_is_clean(tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    first = _event(log)
    fragment = b'{"partial'
    with log.open("ab") as handle:
        handle.write(fragment)
    before = log.read_bytes()
    real = _jsonl._write_all

    def evidence_write_stops_half_way(fd, data):
        real(fd, data[:20])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_jsonl, "_write_all", evidence_write_stops_half_way)
    with pytest.raises(OSError, match="No space"):
        _event(log, code="TRADE_ENTRY")
    monkeypatch.undo()
    assert log.read_bytes() == before                               # nothing cut without evidence
    assert _torn(log).read_bytes() == b""                           # the half copy was cut back

    second = _event(log, code="TRADE_ADD")
    assert read_fleet_events(log) == [first, second]
    [kept] = _all_evidence_parses(log)
    assert base64.b64decode(kept["fragment_b64"]) == fragment


def test_a_half_line_a_killed_copy_left_in_the_evidence_file_is_cut_before_the_next_copy(tmp_path):
    """A SIGKILL cannot cut back; the original bytes are still in the main file, so the next copy replaces it."""
    log = tmp_path / "log.jsonl"
    first = _event(log)
    with log.open("ab") as handle:
        handle.write(b'{"older')
    _event(log)                                                     # an earlier, whole evidence line
    [older] = _all_evidence_parses(log)
    fragment = b'{"partial'
    with log.open("ab") as handle:
        handle.write(fragment)
    with _torn(log).open("ab") as handle:
        handle.write(b'{"fragment_b64":"eyJ')                       # what the killed copy left
    last = _event(log, code="TRADE_ADD")
    kept = _all_evidence_parses(log)
    assert kept[0] == older                                         # an earlier whole line is never touched
    assert base64.b64decode(kept[1]["fragment_b64"]) == fragment and len(kept) == 2
    assert read_fleet_events(log)[0] == first and read_fleet_events(log)[-1] == last


def test_a_failed_fsync_of_the_evidence_file_cuts_the_copy_back_and_cuts_nothing_in_the_log(tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    _event(log)
    with log.open("ab") as handle:
        handle.write(b'{"partial')
    before = log.read_bytes()
    real_fsync, calls = _jsonl.os.fsync, []

    def first_fsync_fails(fd):                                      # the first fsync is the evidence file's
        calls.append(fd)
        if len(calls) == 1:
            raise OSError(5, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(_jsonl.os, "fsync", first_fsync_fails)
    with pytest.raises(OSError, match="Input/output"):
        _event(log, code="TRADE_ENTRY")
    monkeypatch.undo()
    assert log.read_bytes() == before and _torn(log).read_bytes() == b""
    _event(log, code="TRADE_ADD")
    assert len(_all_evidence_parses(log)) == 1


# --- review round 1 (BLOCK-02): the appender waits on its own, with no reader in front of it --------------------------

def test_an_append_waits_for_a_line_another_process_is_still_writing_and_never_cuts_it(tmp_path):
    """No read first: a reader would wait for the lock and leave the append nothing to race."""
    import multiprocessing
    import time
    log = tmp_path / "log.jsonl"
    first = _event(log)
    other = json.loads(log.read_text(encoding="utf-8"))
    other["event_id"], other["code"] = "slow-writer", "TRADE_ENTRY"
    line = (json.dumps(other, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    child = context.Process(target=_slow_writer, args=(str(log), line, ready, 0.5))
    child.start()
    try:
        assert ready.wait(10)
        assert not log.read_bytes().endswith(b"\n")                 # the other line really is half written now
        started = time.monotonic()
        third = _event(log, code="TRADE_ADD")                       # the first thing after the race opens
        assert time.monotonic() - started >= 0.3                    # it waited for the lock
    finally:
        child.join(10)
    assert child.exitcode == 0
    assert [e["event_id"] for e in read_fleet_events(log)] == [first["event_id"], "slow-writer", third["event_id"]]
    assert not _torn(log).exists()                                  # nothing was taken for a fragment
