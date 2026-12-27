"""The snapshot A1 pushes to the observation watcher: collected on A1, checked on arrival, read by ``Remote``.

Nothing here uses ssh or a host: the collector reads files under ``tmp_path``, the receiver reads bytes.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ow = _load("observation_watch")
oe = _load("observation_export")
rc = _load("observation_receive")

UNIT, SINCE = "ops-notify.service", "2026-10-13 04:28:00"
STATE = "/var/lib/ops-notify/state.json"
CLONE = ow.A1_CLONES["mycrypto"]
SHA = "a" * 40


def now():
    return datetime.now(timezone.utc)


def snapshot(at=None, **sections):
    return {"schema": ow.SNAPSHOT_SCHEMA, "generated_at": (at or now()).isoformat(timespec="seconds"),
            "files": {}, "journals": {}, "clones": {}, **sections}


def remote(tmp_path, data):
    path = tmp_path / "a1-snapshot.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return ow.Remote(path)


# --- reading it -----------------------------------------------------------------------------------------------------

def test_the_reader_answers_from_the_snapshot(tmp_path):
    r = remote(tmp_path, snapshot(files={STATE: {"state": "ok", "text": '{"a": 1}'}},
                                  journals={ow.journal_key(UNIT, SINCE): {"state": "ok", "text": "line"}},
                                  clones={CLONE: {"state": "ok", "head": SHA, "text": f"100644 blob {'b' * 40}\tsrc/a.py\n160000 commit {SHA}\tvendor/x\n"}}))
    assert r.read("a1", STATE) == '{"a": 1}' and r.journal("a1", UNIT, SINCE) == "line"
    assert r.git_head("a1", "mycrypto") == r.git_head("a1", "eth-dual-ema") == SHA          # two projects, one clone
    assert r.git_blobs("a1", "mycrypto", ["src/a.py", "src/zzz.py"]) == {"src/a.py": "b" * 40}


def test_missing_is_only_what_a1_called_missing(tmp_path):
    r = remote(tmp_path, snapshot(files={STATE: {"state": "missing"}, ow.DUST_ATTEMPT_PATH: {"state": "error", "error": "Permission denied"}}))
    with pytest.raises(ow.RemoteFileMissing):
        r.read("a1", STATE)
    for path in (ow.DUST_ATTEMPT_PATH, ow.HEALTH_PUBLISH_STATE):                     # an error; an entry that was not sent
        with pytest.raises(ow.RemoteError) as caught:
            r.read("a1", path)
        assert type(caught.value) is ow.RemoteError


@pytest.mark.parametrize("minutes, fresh", [(0, True), (3, True), (31, True), (33, False), (60 * 24, False), (-4, True), (-6, False)])
def test_an_old_or_future_snapshot_is_an_error_never_an_answer(tmp_path, minutes, fresh):
    r = remote(tmp_path, snapshot(now() - timedelta(minutes=minutes), files={STATE: {"state": "missing"}}))
    with pytest.raises(ow.RemoteError) as caught:
        r.read("a1", STATE)
    assert (type(caught.value) is ow.RemoteFileMissing) is fresh          # too old: not even "missing" may be believed


@pytest.mark.parametrize("data", ["", "not json", "[]", '{"schema": "other/v1"}', json.dumps({"schema": ow.SNAPSHOT_SCHEMA}),
                                  json.dumps({"schema": ow.SNAPSHOT_SCHEMA, "generated_at": "yesterday"}),
                                  json.dumps(snapshot(files=[])), json.dumps(snapshot(files={STATE: "text"})),
                                  json.dumps(snapshot(files={STATE: {"state": "ok"}})), json.dumps(snapshot(files={STATE: {"state": "new", "text": "x"}}))])
def test_a_broken_snapshot_is_an_error(tmp_path, data):
    with pytest.raises(ow.RemoteError) as caught:
        remote(tmp_path, data).read("a1", STATE)
    assert type(caught.value) is ow.RemoteError


def test_no_snapshot_at_all_makes_the_checks_report_broken(tmp_path):
    items = ow.run_checks(ow.Remote(tmp_path / "none.json"), now(), {}, [c for c in ow.CHECKS if c.id == "pending-expired"])
    assert items["pending-expired"]["state"] == ow.ERROR and "observation-export" in items["pending-expired"]["summary"]


def test_clone_questions_stay_inside_the_listed_clones_and_plain_paths(tmp_path):
    r = remote(tmp_path, snapshot(clones={CLONE: {"state": "ok", "head": "not a sha", "text": ""}}))
    for host, key in (("dev", "mycrypto"), ("a1", "ops-notify"), ("a1", "../../etc"), ("a1", "my-crypto-bot")):
        with pytest.raises(ow.RemoteError, match="not allowed"):
            r.git_head(host, key)
        with pytest.raises(ow.RemoteError, match="not allowed"):
            r.git_blobs(host, key, ["src/a.py"])
    for bad in (["../etc/passwd"], ["src/../../x"], ["-rf"], ["a b"], ["a\nb"], ["/abs/path"], [""], ["src/a.py", "--output=/x"]):
        with pytest.raises(ow.RemoteError, match="refusing"):
            r.git_blobs("a1", "mycrypto", bad)
    with pytest.raises(ow.RemoteError, match="unexpected head"):
        r.git_head("a1", "mycrypto")
    with pytest.raises(ow.RemoteError, match="empty"):                    # not "no file is on A1"
        r.git_blobs("a1", "mycrypto", ["src/a.py"])


@pytest.mark.parametrize("line, matters", [
    ("x ops-notify[1]: notices=0 attempted=0 sent=0 consecutive_send_failures=0", False),
    ("x ops-notify[1]: notices=1 attempted=1 sent=1 consecutive_send_failures=0", True),
    ("x ops-notify[1]: notices=0 attempted=1 sent=0 consecutive_send_failures=0", True),
    ("x ops-notify[1]: notices=0 attempted=0 sent=0 consecutive_send_failures=2", True),
    ("x ops-notify[1]: reminder_send_failed", True), ("x systemd[1]: Starting ops-notify.service", False)])
def test_only_journal_lines_that_change_a_result_are_sent(line, matters):
    assert ow.journal_line_matters(line) is matters


# --- collecting it --------------------------------------------------------------------------------------------------

def test_the_collector_reads_exactly_the_shared_list():
    seen = []

    def note(*args):
        seen.append(args)
        return {"state": "missing"}

    data = oe.collect(file=note, journal=note, clone=note)
    assert {a[0] for a in seen if len(a) == 1} == ow.A1_PATHS | set(ow.A1_CLONES.values())
    assert {a for a in seen if len(a) == 2} == ow.A1_JOURNALS
    assert set(data["files"]) == ow.A1_PATHS and data["schema"] == rc.SCHEMA == ow.SNAPSHOT_SCHEMA
    assert not any(word in path for path in ow.A1_PATHS for word in (".env", "/etc/", ".ssh", "key"))


def test_a_file_is_ok_missing_or_an_error(tmp_path):
    good = tmp_path / "a.json"
    good.write_text("好", encoding="utf-8")
    assert oe.read_file(str(good)) == {"state": "ok", "text": "好"}
    assert oe.read_file(str(tmp_path / "none")) == {"state": "missing"}
    (tmp_path / "bad").write_bytes(b"\xff\xfe")
    os.mkfifo(tmp_path / "pipe")
    for name in ("bad", "pipe"):
        assert oe.read_file(str(tmp_path / name))["state"] == "error"
    assert oe.read_file(str(tmp_path))["state"] == "error"


def test_a_planted_link_is_refused_not_followed(tmp_path):
    """The strategies' accounts can write these directories and this runs as root: a link must not fetch another file."""
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "f").write_text("SECRET", encoding="utf-8")
    (tmp_path / "file-link").symlink_to(secret / "f")
    (tmp_path / "dir-link").symlink_to(secret)
    for path in (tmp_path / "file-link", tmp_path / "dir-link" / "f"):
        entry = oe.read_file(str(path))
        assert entry["state"] == "error" and "SECRET" not in json.dumps(entry)


def test_a_file_over_the_limit_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(oe, "MAX_FILE_BYTES", 3)
    (tmp_path / "f").write_text("1234", encoding="utf-8")
    assert oe.read_file(str(tmp_path / "f"))["state"] == "error"


def test_a_clone_gives_its_commit_and_that_commits_files(tmp_path):
    def git(*words):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    assert oe.read_clone(str(tmp_path))["state"] == "error"                          # no commit yet
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-q", "-m", "one")
    entry = oe.read_clone(str(tmp_path))
    assert entry["head"] == git("rev-parse", "HEAD") and ow._parse_ls_tree(entry["text"]) == {"a.py": git("rev-parse", "HEAD:a.py")}
    assert oe.read_clone(str(tmp_path / "none"))["state"] == "error"


def _fake_journal(tmp_path, monkeypatch, body):
    stub = tmp_path / "journalctl"
    stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_the_journal_is_filtered_and_a_failure_is_an_error(tmp_path, monkeypatch):
    _fake_journal(tmp_path, monkeypatch, "echo quiet; echo 'a reminder_send_failed'")
    assert oe.read_journal(UNIT, SINCE) == {"state": "ok", "text": "a reminder_send_failed"}
    monkeypatch.setattr(oe, "MAX_JOURNAL_KEPT_BYTES", 5)
    assert oe.read_journal(UNIT, SINCE)["state"] == "error"
    _fake_journal(tmp_path, monkeypatch, "echo 'a reminder_send_failed'; exit 1")    # half an answer is no answer
    monkeypatch.setattr(oe, "MAX_JOURNAL_KEPT_BYTES", 500)
    assert oe.read_journal(UNIT, SINCE)["state"] == "error"


def test_the_summary_shows_no_contents():
    data = oe.collect(file=lambda p: {"state": "ok", "text": "PRIVATE-LEDGER"}, journal=lambda u, s: {"state": "missing"},
                      clone=lambda d: {"state": "error", "error": "no clone"})
    assert "PRIVATE-LEDGER" not in oe.summary(data) and "14 chars" in oe.summary(data)


def test_the_push_uses_only_its_own_key_and_the_pinned_host(monkeypatch):
    calls = []
    monkeypatch.setattr(oe.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)) or subprocess.CompletedProcess(argv, 0, b"", b""))
    for name in ("TARGET", "KEY", "KNOWN_HOSTS"):
        monkeypatch.delenv(f"OBSERVATION_PUSH_{name}", raising=False)
    assert oe.push(b"m") == 2 and not calls
    monkeypatch.setenv("OBSERVATION_PUSH_TARGET", "obs-inbox@192.0.2.9")
    monkeypatch.setenv("OBSERVATION_PUSH_KEY", "/etc/observation-export/push_key")
    monkeypatch.setenv("OBSERVATION_PUSH_KNOWN_HOSTS", "/etc/observation-export/known_hosts")
    assert oe.push(b"m") == 0
    argv, kw = calls[0]
    assert argv[-1] == "obs-inbox@192.0.2.9" and argv[argv.index("-i") + 1] == "/etc/observation-export/push_key" and kw["input"] == b"m"
    for option in ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/etc/observation-export/known_hosts"):
        assert option in argv
    monkeypatch.setattr(oe.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 255, b"", b"refused"))
    assert oe.push(b"m") == 1


# --- receiving it ---------------------------------------------------------------------------------------------------

def test_what_the_collector_packs_the_receiver_stores_and_the_reader_reads(tmp_path):
    data = snapshot(files={STATE: {"state": "ok", "text": "好"}})
    target = tmp_path / "a1-snapshot.json"
    rc.receive(io.BytesIO(oe.pack(data)), target)
    assert ow.Remote(target).read("a1", STATE) == "好" and target.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["a1-snapshot.json"]


def _message(body, digest=None, length=None):
    return f"{rc.SCHEMA} {digest or hashlib.sha256(body).hexdigest()} {len(body) if length is None else length}\n".encode() + body


@pytest.mark.parametrize("make", [
    lambda good: b"", lambda good: b"id\n", lambda good: good[:-1], lambda good: good + b"x", lambda good: good.replace(b"files", b"filez"),
    lambda good: _message(b"{}"), lambda good: _message(b"[]"), lambda good: _message(b"not json"), lambda good: _message(b"[" * 200000),
    lambda good: _message(b"{}", length=rc.MAX_BYTES + 1),
    lambda good: _message(json.dumps({"schema": rc.SCHEMA, "generated_at": "2026-12-27T00:00:00"}).encode()),
    lambda good: _message(json.dumps({"schema": rc.SCHEMA, "generated_at": 5}).encode()),
    lambda good: oe.pack(snapshot(now() + timedelta(minutes=6)))])
def test_anything_else_is_refused_and_the_stored_snapshot_stays(tmp_path, make):
    target = tmp_path / "a1-snapshot.json"
    good = oe.pack(snapshot())
    rc.receive(io.BytesIO(good), target)
    before = target.read_bytes()
    with pytest.raises(rc.Refused):
        rc.receive(io.BytesIO(make(good)), target)
    assert target.read_bytes() == before and len(list(tmp_path.iterdir())) == 1


def test_an_older_snapshot_never_replaces_a_newer_one_but_a_broken_file_is_replaced(tmp_path):
    target = tmp_path / "a1-snapshot.json"
    target.write_text("half a file", encoding="utf-8")
    rc.receive(io.BytesIO(oe.pack(snapshot())), target)
    with pytest.raises(rc.Refused, match="older"):
        rc.receive(io.BytesIO(oe.pack(snapshot(now() - timedelta(minutes=30)))), target)


# --- installing it --------------------------------------------------------------------------------------------------

def _authorized(key, sender):
    script = f'source "{_ROOT}/deploy/observation-watch/watch_inbox.sh"; watch_authorized_key "$1" "$2"'
    return subprocess.run(["bash", "-c", script, "x", key, sender], capture_output=True, text=True)


def test_the_only_key_can_do_nothing_but_run_the_receiver_from_a1():
    run = _authorized("ssh-ed25519 AAAAC3Nz", "192.0.2.25")
    assert run.returncode == 0 and run.stdout == (
        'restrict,from="192.0.2.25",command="/usr/bin/python3 -I /opt/observation-watch/observation_receive.py '
        f'{ow.DEFAULT_SNAPSHOT}" ssh-ed25519 AAAAC3Nz observation-export\n')


@pytest.mark.parametrize("key, sender", [("", "192.0.2.25"), ("ssh-rsa AAAA", "192.0.2.25"), ('ssh-ed25519 AAAA\nssh-ed25519 BBBB', "192.0.2.25"),
                                         ("ssh-ed25519 AAAA", ""), ("ssh-ed25519 AAAA", "*"), ("ssh-ed25519 AAAA", '192.0.2.25",command="sh')])
def test_an_odd_key_or_sender_is_refused(key, sender):
    run = _authorized(key, sender)
    assert run.returncode != 0 and run.stdout == ""


def test_the_a1_unit_can_read_but_not_write_and_the_timer_leads_the_watcher():
    folder = _ROOT / "deploy" / "observation-export"
    unit = (folder / "observation-export.service").read_text(encoding="utf-8").splitlines()
    for line in ("CapabilityBoundingSet=CAP_DAC_READ_SEARCH", "NoNewPrivileges=true", "ProtectSystem=strict", "ProtectHome=read-only"):
        assert line in unit
    assert not any(line.startswith("ReadWritePaths") for line in unit)
    assert "OnCalendar=*:27,57" in (folder / "observation-export.timer").read_text(encoding="utf-8")
    assert timedelta(minutes=30) < ow.SNAPSHOT_MAX_AGE < timedelta(minutes=33)       # a manual run always works, one missed push never passes
    installer = (folder / "install.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in installer and "START_TIMER=${START_TIMER:-0}" in installer
    assert 'cat "$CONF/push_key"' not in installer and "authorized_keys" not in installer


def test_the_dev_installer_needs_no_key_to_a1():
    for name in ("install.sh", "watch_preflight.sh", "watch_inbox.sh", "observation-watch.service"):
        text = (_ROOT / "deploy" / "observation-watch" / name).read_text(encoding="utf-8")
        assert "oci_a1_key" not in text and "161.33.186.220" not in text
