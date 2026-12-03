#!/usr/bin/env python3
"""Observation-area watcher (f-43): watches, read-only, for the events the progress page's 「觀察區」 is waiting for.

The observation area lists things that can only be verified when something happens in production (the next real
status alert, the next real trade ...).  Each *check* here knows

  * how to see that the event happened (read-only: files under /opt/<repo>/audit, /var/lib/..., the ops-notify journal,
    the commit a strategy clone on A1 is at, the blobs of cited files in those clones),
  * what "as expected" means mechanically, and what "not as expected" means,
  * whether a mechanical pass is enough to close the item (``closable``) or the operator must still look at a phone
    (``needs_human``).

A run writes ``state.json`` (the result of every check) and sends ONE message when a check changes into
``observed`` or ``failed`` (never again for the same thing; see ``notified_key``).  The message goes to LINE (the
channel the operator watches first); only after LINE has failed for ``LINE_FAILED_RUNS_BEFORE_TELEGRAM`` runs in a row for
that same message is it sent once to Telegram instead, saying so.  Once a result has been acked (``ack``) it is not
announced again if the check leaves ``observed`` and comes back with the same ``key``.  The progress-page items are closed
or reopened by Claude as soon as it sees the message or reads ``state.json`` (start / end of a session) -- this tool
decides nothing about the page, and a script cannot judge what it cannot measure.

Everything here is standard library only and runs unprivileged on the dev host; production (A1) is read over ssh with
``sudo cat`` / ``sudo journalctl`` on a fixed whitelist of paths and units (see ``Remote``).

    python3 scripts/observation_watch.py run          # check everything, notify on changes
    python3 scripts/observation_watch.py run --dry-run
    python3 scripts/observation_watch.py report [--json]
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

TAIPEI = timezone(timedelta(hours=8))
A1_SSH_TARGET = "ubuntu@161.33.186.220"
DEFAULT_STATE = Path.home() / ".local" / "state" / "observation-watch" / "state.json"

OBSERVED, WAITING, FAILED, ERROR = "observed", "waiting", "failed", "error"
ERRORS_BEFORE_NOTICE = 3
LINE_FAILED_RUNS_BEFORE_TELEGRAM = 2     # runs are 30 minutes apart: about an hour of LINE not working
LINE_TEXT_LIMIT = 4900                   # LINE's text message limit is 5000 characters

# --- strategies ---------------------------------------------------------------------------------------------------

REPOS = {
    "seykota": "ed-seykota-systematic-trend-following",
    "momentum": "mexc-4h-momentum-trailing-stop",
    "mycrypto": "my-crypto-bot",
    "btc-competition": "btc-bull-market-competition",
}
SHEET_NAMES = {"seykota": "舊趨勢策略", "momentum": "動能策略", "mycrypto": "加密策略", "btc-competition": "競賽策略"}
LABELS = SHEET_NAMES  # the glossary's Chinese names are also the sheet tab names (the retired strategy's tab was renamed 舊趨勢策略 on 2026-11-17; 競賽策略・流星版 has its own tab)


def audit(key: str, name: str) -> str:
    return f"/opt/{REPOS[key]}/audit/{name}"


# --- read-only access ----------------------------------------------------------------------------------------------

class RemoteError(RuntimeError):
    """A read failed (host unreachable, file missing, path not on the whitelist)."""


class RemoteFileMissing(RemoteError):
    """``cat`` ran on the host and said the file is not there -- the only failure a caller may read as "nothing to see".
    A refused permission, a failed ``sudo``, an unreachable host or a timeout stay plain ``RemoteError`` (an unobservable
    state must never look like "the event has not happened")."""


#: f-45: the health-reading publisher's own state (same path on A1 and on the dev host).
HEALTH_PUBLISH_STATE = "/var/lib/ops-notify/health-publish-state.json"
#: f-66: the competition's dust-convert attempt record (``state/dust_convert_attempt.json``), A1 only.
DUST_ATTEMPT_PATH = f"/opt/{REPOS['btc-competition']}/state/dust_convert_attempt.json"


#: 5d-5：競賽策略・流星版（V11，專案代號 trend-meteor）在開發機的檔案（`deploy/install_trend_meteor.sh` 裝在 /opt/trend-meteor）。`dev-v11-cycle` 讀開發機這一份；`yearly-rebalance` 讀 A1 的同路徑。
V11_DIR = "/opt/trend-meteor"
V11_STATE = f"{V11_DIR}/meteor-state/state.json"
V11_HEARTBEAT = f"{V11_DIR}/meteor-state/heartbeat.json"
V11_LEDGER_STATUS = f"{V11_DIR}/meteor-audit/ledger_status.json"
V11_LEDGER = f"{V11_DIR}/meteor-audit/trading_ledger.jsonl"
#: f-103: what the yearly 50/50 rebalance between the competition strategy (spot) and 競賽策略・流星版 (futures) is judged from, on A1.
METEOR_EXCHANGE = f"{V11_DIR}/meteor-audit/exchange_state.json"
COMPETITION_STATE = f"/opt/{REPOS['btc-competition']}/state/bot_state.json"
COMPETITION_EXCHANGE = audit("btc-competition", "exchange_state.json")
#: the daily run's own heartbeat: a failed run writes "error" here even when it cannot touch the state file
COMPETITION_HEARTBEAT = f"/opt/{REPOS['btc-competition']}/state/heartbeat.json"


def _allowed_paths() -> frozenset[str]:
    """Exactly the files the checks below read -- nothing else under /opt, /var/lib or anywhere is readable."""
    paths = {"/var/lib/portfolio-query/my-crypto-bot/current.json", "/var/lib/ops-notify/state.json",
             HEALTH_PUBLISH_STATE, DUST_ATTEMPT_PATH}
    for key in REPOS:
        paths |= {audit(key, name) for name in ("ledger_status.json", "google_reconcile_status.json", "trading_ledger.jsonl")}
    paths |= {audit(key, "fleet_event_log.jsonl") for key in ("seykota", "momentum", "btc-competition")}
    paths |= {V11_STATE, V11_HEARTBEAT, V11_LEDGER_STATUS, V11_LEDGER}
    paths |= {METEOR_EXCHANGE, COMPETITION_STATE, COMPETITION_EXCHANGE, COMPETITION_HEARTBEAT}
    paths.add(f"/opt/{REPOS['mycrypto']}/state/state.json")      # x5b: a moved stop shows up only as a new stop_plan_order_id
    return frozenset(paths)


ALLOWED_PATHS = _allowed_paths()
#: A1 deploys by pulling ``operations`` in these clones and running the repo's installer, so a clone's HEAD is the
#: commit that was deployed.  Exactly these directories, and only ``rev-parse HEAD``, may be asked.
#: Registry projects whose files the registry checks compare with A1: ``REPOS`` plus 競賽策略・流星版 (``trend-meteor``), which lives in the
#: same repo -- and the same A1 deploy clone -- as the retired 舊趨勢策略.  ``REPOS`` itself stays the strategies whose A1 audit/state
#: files other checks read.
REGISTRY_REPOS = {**REPOS, "trend-meteor": REPOS["seykota"]}
A1_CLONES = {key: f"/home/ubuntu/src/{name}" for key, name in REGISTRY_REPOS.items()}
_SHA40 = re.compile(r"[0-9a-f]{40}")
_SAFE_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
_LS_TREE_LINE = re.compile(r"^\d{6} blob ([0-9a-f]{40})\t(.+)$")


def _parse_ls_tree(text: str, source: str = "git ls-tree") -> dict[str, str]:
    """``{path: blob}`` from ``git ls-tree`` output.  A non-empty line that is not ``<mode> blob <sha>\\t<path>`` is an error:
    quietly skipping it would turn "could not read the tree" into "the file is not there" (review of #199)."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _LS_TREE_LINE.match(line)
        if not match:
            raise RemoteError(f"{source}: unrecognised output line {line[:80]!r}")
        found[match.group(2)] = match.group(1)
    return found


ALLOWED_UNITS = frozenset({"ops-notify.service"})
_SINCE_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")


class Remote:
    """Reads files and journals on ``a1`` (over ssh) or ``dev`` (this machine, through ``sudo -n``).

    Only whitelisted arguments ever reach a shell: a path must be one of ``ALLOWED_PATHS`` (exact strings), a unit one of
    ``ALLOWED_UNITS``, a time must ``fullmatch`` ``_SINCE_RE``; the remote command is built with ``shlex.quote``.
    (What the unprivileged ssh user may ``sudo`` is a separate, wider permission on the hosts; this class is what keeps
    this tool inside the list above.)"""

    def __init__(self, ssh_key: str | None = None, timeout: int = 60):
        self.ssh_key = ssh_key or os.environ.get("OBSERVATION_WATCH_SSH_KEY") or str(Path.home() / ".ssh" / "oci_a1_key")
        self.timeout = timeout

    def _run(self, host: str, words: list[str]) -> str:
        if host == "a1":
            argv = ["ssh", "-i", self.ssh_key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                    "-o", "StrictHostKeyChecking=yes", A1_SSH_TARGET, "sudo " + " ".join(shlex.quote(w) for w in words)]
        elif host == "dev":
            argv = ["sudo", "-n", *words]
        else:
            raise RemoteError(f"unknown host {host!r}")
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RemoteError(f"{host}: {type(exc).__name__}: {exc}") from exc
        if done.returncode != 0:
            message = f"{host}: {' '.join(words[:2])} exit {done.returncode}: {done.stderr.strip()[:120]}"
            if (words[0] == "cat" and done.returncode == 1 and len(words) == 2
                    and done.stderr.strip() == f"cat: {words[1]}: No such file or directory"):
                raise RemoteFileMissing(message)
            raise RemoteError(message)
        return done.stdout

    def read(self, host: str, path: str) -> str:
        if path not in ALLOWED_PATHS:
            raise RemoteError(f"path not on the read whitelist: {path!r}")
        return self._run(host, ["cat", path])

    def git_head(self, host: str, key: str) -> str:
        """The commit the deploy clone of strategy ``key`` is at (A1 only)."""
        if host != "a1" or key not in A1_CLONES:
            raise RemoteError(f"git head not allowed: {host!r} {key!r}")
        directory = A1_CLONES[key]
        sha = self._run(host, ["git", "-c", f"safe.directory={directory}", "-C", directory, "rev-parse", "HEAD"]).strip()
        if not _SHA40.fullmatch(sha):
            raise RemoteError(f"{host}: {key}: unexpected rev-parse output {sha[:60]!r}")
        return sha

    def git_blobs(self, host: str, key: str, paths: list[str]) -> dict[str, str]:
        """``{path: blob sha}`` of ``paths`` in the HEAD of strategy ``key``'s deploy clone on A1; a path the clone does not
        have is simply absent.  Only ``git ls-tree -r HEAD -- <paths>``; every path must look like a repo-relative path."""
        if host != "a1" or key not in A1_CLONES:
            raise RemoteError(f"git blobs not allowed: {host!r} {key!r}")
        bad = [p for p in paths if not _SAFE_PATH.fullmatch(p) or ".." in p.split("/")]
        if bad:
            raise RemoteError(f"git blobs: refusing paths {bad[:3]!r}")
        directory, found = A1_CLONES[key], {}
        for start in range(0, len(paths), 80):
            chunk = paths[start:start + 80]
            if chunk:
                out = self._run(host, ["git", "-c", f"safe.directory={directory}", "-C", directory, "ls-tree", "-r", "HEAD", "--", *chunk])
                found.update(_parse_ls_tree(out, "A1 " + key))
        return found

    def journal(self, host: str, unit: str, since_utc: str) -> str:
        if unit not in ALLOWED_UNITS or not _SINCE_RE.fullmatch(since_utc):
            raise RemoteError(f"journal arguments not allowed: {unit!r} {since_utc!r}")
        return self._run(host, ["journalctl", "-u", unit, "--since", since_utc + " UTC", "--utc", "--no-pager", "-q"])


# --- helpers -----------------------------------------------------------------------------------------------------

def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def taipei(moment: datetime) -> str:
    return moment.astimezone(TAIPEI).strftime("%m/%d %H:%M")


def taipei_text(value: Any) -> str:
    """An ISO time (any offset) as ``MM/DD HH:MM`` Taipei time; the raw text when it cannot be read, "（沒有）" when empty.
    Every time shown to the operator goes through here: a UTC or Tokyo (A1 journal) time pasted into a notice made the
    operator convert it by hand (2026-10-23: "最後一次 2026-10-23T05:10:00+00:00")."""
    if value in (None, ""):
        return "（沒有）"
    moment = parse_time(value if isinstance(value, str) else None)
    return taipei(moment) + "（台北）" if moment else str(value)


def a1_journal_time(prefix: str, year: int) -> str:
    """The ``Oct 13 06:00:04`` prefix of an A1 journal line (the host runs on Tokyo time, UTC+9) as Taipei time."""
    try:
        moment = datetime.strptime(f"{year} {prefix.strip()}", "%Y %b %d %H:%M:%S").replace(tzinfo=timezone(timedelta(hours=9)))
    except ValueError:
        return prefix
    return taipei(moment) + "（台北）"


def jsonl(text: str) -> Iterator[dict[str, Any]]:
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def load_json(remote: Remote, host: str, path: str) -> dict[str, Any]:
    try:
        data = json.loads(remote.read(host, path))
    except ValueError as exc:
        raise RemoteError(f"{path}: not JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise RemoteError(f"{path}: not a JSON object")
    return data


def is_test_event(event: Mapping[str, Any]) -> bool:
    """Controlled tests mark themselves (``details.test`` / ``evidence.test``) and are not what we are waiting for."""
    return any(isinstance(event.get(k), Mapping) and event[k].get("test") is True for k in ("details", "evidence"))


@dataclass
class Context:
    remote: Remote
    now: datetime
    previous: Mapping[str, Any] = field(default_factory=dict)   # this check's stored state from the last run
    notified: str = ""                                          # ``state:key`` of the last message that was DELIVERED
    confirmed: str = ""                                         # ``state:key`` the operator confirmed (``confirm``)


@dataclass
class Result:
    state: str
    summary: str
    evidence: list[str] = field(default_factory=list)
    needs_human: bool = False      # a mechanical pass is not enough: the operator must look at something (phone, sheet)
    closable: bool = False         # every criterion is mechanical and met: the item can be closed with this evidence
    key: str = ""                  # identifies WHAT was observed; the same key is announced once
    extra: dict[str, Any] = field(default_factory=dict)   # carried to the next run (see ``Context.previous``)
    tail: str = ""                 # replaces the notice's standard closing line, for a result that is not closed that way


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    covers: tuple[str, ...]        # progress-page item ids this check can close or reopen
    run: Callable[[Context], Result]


# --- checks -------------------------------------------------------------------------------------------------------

def _fresh(moment: datetime | None, now: datetime, minutes: int) -> bool:
    return moment is not None and abs((now - moment).total_seconds()) <= minutes * 60


RECONCILE_GRACE = timedelta(minutes=61)   # a new trade may legitimately be missing from the sheet for 60 minutes


def reconcile_covers(status: Mapping[str, Any], last_trade: datetime, now: datetime) -> str:
    """Did the ledger-vs-sheet check run AFTER the grace period of the newest trade had passed?

    ``covered``  -- it did, and found everything on the sheet (RECONCILED);
    ``diverged`` -- it did, and the sheet disagrees;
    ``pending``  -- it has not (yet) looked at this trade with the grace expired, or its answer is unknown/stale.
    A RECONCILED that predates the trade (or is still inside its grace) proves nothing about it."""
    checked = parse_time(status.get("checked_at"))
    if checked is None or checked < last_trade + RECONCILE_GRACE or not _fresh(checked, now, 90):
        return "pending"
    return {"RECONCILED": "covered", "DIVERGED": "diverged"}.get(str(status.get("value")), "pending")


_F26_BASELINE = datetime(2026, 10, 9, 9, 30, tzinfo=timezone.utc)   # 2026-10-09 台北 17:30: tab names switched to Chinese
_TRADE_TYPES = ("trade_open", "trade_close", "spot_fill")


def _trades_after(events: Iterable[dict[str, Any]], after: datetime, types: Iterable[str] = _TRADE_TYPES) -> list[dict[str, Any]]:
    out = []
    for event in events:
        moment = parse_time(event.get("event_time"))
        if event.get("event_type") in types and moment and moment > after and event.get("execution_mode", "LIVE") == "LIVE":
            out.append(event)
    return out


# A strategy that WAS freshly confirmed stays listed as confirmed for at most this long while the Google check cannot say
# anything new about it (a read that timed out, or a new trade still inside its 60-minute grace).  Past it, or when the
# reconcile itself has stopped, it goes back to waiting.
F26_CARRY_HOURS = 3


def reconcile_pending_reason(status: Mapping[str, Any], last_trade: datetime, now: datetime) -> str:
    """Why ``reconcile_covers`` said ``pending``: ``unknown`` (the check ran lately but could not read Google), ``grace`` (it
    ran lately, but the newest trade is still inside its grace period) or ``stale`` (it has not run lately / has no time /
    gave an answer other than RECONCILED, DIVERGED or UNKNOWN)."""
    checked = parse_time(status.get("checked_at"))
    if checked is None or not _fresh(checked, now, 90):
        return "stale"
    value = str(status.get("value"))
    if value == "UNKNOWN":
        return "unknown"
    if value in ("RECONCILED", "DIVERGED") and checked < last_trade + RECONCILE_GRACE:
        return "grace"                                  # only an answer the check knows how to read can be "still inside the grace"
    return "stale"


def check_sheet_tab_names(ctx: Context) -> Result:
    """f-26: each strategy's next real trade goes through the Chinese tab name and the ledger-vs-sheet check agrees.

    A strategy confirmed in an earlier run is not dropped back to "waiting" for a moment in which the check cannot say
    anything new about it -- the Google read of this round failed (UNKNOWN) or a newer trade is still inside its grace.  It
    stays listed as confirmed, with the reason and the time of the confirmation it rests on, for up to ``F26_CARRY_HOURS``.
    That carried line is display only: it never counts toward closing (every strategy must be freshly covered for that),
    and a DIVERGED answer after the grace, a wrong tab name or a stale reconcile still change the result at once."""
    ok, carried, waiting, bad, evidence = [], [], [], [], []
    remembered = (ctx.previous or {}).get("covered")
    remembered = remembered if isinstance(remembered, dict) else {}             # a damaged memory is no memory
    covered_now: dict[str, dict[str, str]] = {}
    for key in _ACTIVE_A1_STRATEGIES:                     # 舊趨勢策略 2026-11-18 在 A1 下線：不再有新交易，不看它（進度頁 f-96）
        status = load_json(ctx.remote, "a1", audit(key, "google_reconcile_status.json"))
        trades = _trades_after(jsonl(ctx.remote.read("a1", audit(key, "trading_ledger.jsonl"))), _F26_BASELINE)
        name = LABELS[key]
        if status.get("sheet_name") != SHEET_NAMES[key]:
            bad.append(name)
            evidence.append(f"{name}：對帳讀的分頁是 {status.get('sheet_name')!r}，應為 {SHEET_NAMES[key]!r}")
            continue
        if not trades:
            waiting.append(name)
            continue
        last = max(parse_time(t["event_time"]) for t in trades)
        verdict = reconcile_covers(status, last, ctx.now)
        if verdict == "covered":
            ok.append(name)
            covered_now[key] = {"at": ctx.now.isoformat(timespec="seconds"), "last_trade": last.isoformat(timespec="seconds")}
            evidence.append(f"{name}：{len(trades)} 筆新交易（最近 {taipei(last)} 台北），之後的 Google 表對帳（{taipei(parse_time(status['checked_at']))}）一致")
        elif verdict == "diverged":
            bad.append(name)
            evidence.append(f"{name}：最近一筆新交易已過 60 分鐘寬限，之後的 Google 表對帳仍是 DIVERGED")
        else:
            earlier = remembered.get(key)
            earlier = earlier if isinstance(earlier, dict) else {}
            since = parse_time(earlier.get("at"))
            reason = reconcile_pending_reason(status, last, ctx.now)
            # the confirmation must lie in the PAST and be at most F26_CARRY_HOURS old: a time in the future (a clock
            # fault, a damaged file) never extends the carry (review of #252)
            if (since is not None and timedelta(0) <= ctx.now - since <= timedelta(hours=F26_CARRY_HOURS)
                    and reason in ("unknown", "grace")):
                carried.append((name, reason, since))
                covered_now[key] = dict(earlier)                      # keep the ORIGINAL confirmation time: the bound never slides
                why = ("這一輪對帳讀不到 Google 表（UNKNOWN），下一輪會再試" if reason == "unknown"
                       else f"最近一筆新交易（{taipei(last)} 台北）還在 60 分鐘對帳寬限內，這筆還不算已確認")
                evidence.append(f"{name}：{why}；沿用 {taipei(since)} 台北的確認，最久 {F26_CARRY_HOURS} 小時")
            else:
                waiting.append(name)
    if bad:
        return Result(FAILED, "新分頁名有策略不符合預期：" + "、".join(bad), evidence, key="bad:" + ",".join(bad), extra={"covered": covered_now})
    if not waiting and not carried:
        return Result(OBSERVED, "三支策略的新交易都走新分頁名，帳本對 Google 表一致。", evidence, closable=True, key="all",
                      extra={"covered": covered_now})
    confirmed = [*ok, *(f"{name}（{'本輪讀不到 Google 表' if reason == 'unknown' else '新交易在對帳寬限內'}，沿用 {taipei(since)} 的確認）"
                        for name, reason, since in carried)]
    summary = ("已確認：" + "、".join(confirmed) + "；" if confirmed else "")
    summary += ("還在等新交易：" + "、".join(waiting)) if waiting else "沿用的確認要等下一輪對帳重新確認後才能結案"
    return Result(WAITING, summary, evidence, extra={"covered": covered_now})


def check_competition_fill(ctx: Context) -> Result:
    """e-2: the competition strategy's next real spot fill reaches the sheet as a spot_fill row."""
    events = jsonl(ctx.remote.read("a1", audit("btc-competition", "trading_ledger.jsonl")))
    fills = _trades_after(events, datetime(2026, 10, 9, 0, 0, tzinfo=timezone.utc), ("spot_fill",))
    if not fills:
        return Result(WAITING, "競賽策略還沒有新的現貨成交。")
    status = load_json(ctx.remote, "a1", audit("btc-competition", "google_reconcile_status.json"))
    last = max(parse_time(f["event_time"]) for f in fills)
    verdict = reconcile_covers(status, last, ctx.now)
    if verdict == "covered":
        return Result(OBSERVED, "競賽策略有新的現貨成交，成交後的 Google 表對帳一致。",
                      [f"{len(fills)} 筆新成交，最近 {taipei(last)}（台北）；對帳（{taipei(parse_time(status['checked_at']))}）：{status.get('note')}"],
                      closable=True, key=str(len(fills)))
    if verdict == "diverged":
        return Result(FAILED, "競賽策略有新的現貨成交，過了寬限之後 Google 表對帳仍對不上。", [f"對帳：{status.get('note')}"])
    return Result(WAITING, "競賽策略有新成交，等成交寬限期過後的 Google 表對帳。", [f"對帳={status.get('value')}，檢查時間 {taipei_text(status.get('checked_at'))}"])


V11_HEARTBEAT_MAX_AGE = timedelta(hours=26)      # 每日單元一天跑一次（00:10 UTC）；超過 26 小時沒有新的心跳＝這一天沒跑成


def check_dev_v11_cycle(ctx: Context) -> Result:
    """P3（進度頁 phase-v10-p3）：V11 在開發機測試網完整跑一個日循環——每日單元跑完、有成交、帳本對交易所對帳一致、沒有安全暫停。

    只在開發機看（A1 還沒有 V11）。V11 還沒裝或還沒跑過第一輪＝『等待』（不是錯誤）；裝了之後任何一項不對就說出來。
    **這支檢查只做機械的部分**：測試網能不能走到空單（勝者要有測試網永續）、Google 表上看起來對不對、幣安測試網介面上的持倉，要人看，所以永遠 `needs_human`、不會 `closable`。"""
    try:
        state = load_json(ctx.remote, "dev", V11_STATE)
    except RemoteFileMissing:
        return Result(WAITING, "V11（競賽策略・流星版）還沒裝到開發機，或還沒跑過第一輪（沒有狀態檔）。")
    halt = state.get("safe_halt")
    if isinstance(halt, Mapping) and halt.get("active") is True:
        return Result(FAILED, f"開發機的 V11 處於安全暫停：{halt.get('code')}。", [f"原因：{str(halt.get('reason'))[:160]}；開始 {taipei_text(halt.get('since'))}",
                                                                              "解除要用 trend-meteor-resume（先 preview）；STATE_FILE_CORRUPT 要先確認交易所是空的。"], key=str(halt.get("code")))
    if state.get("execution_mode") != "DEMO":
        return Result(FAILED, f"開發機的 V11 執行模式不是 DEMO（{state.get('execution_mode')!r}）。開發機只能打測試網。", key=str(state.get("execution_mode")))
    try:
        beat = load_json(ctx.remote, "dev", V11_HEARTBEAT)
    except RemoteFileMissing:
        return Result(WAITING, "開發機的 V11 還沒有每日單元的心跳（第一輪還沒跑完）。")
    beat_at = parse_time(beat.get("at") or beat.get("strategy_heartbeat_at") or beat.get("updated_at"))
    if beat.get("outcome") != "ok" or beat_at is None or ctx.now - beat_at > V11_HEARTBEAT_MAX_AGE:
        return Result(WAITING, "開發機的 V11 每日單元最近一輪不是正常走完，或太久沒有心跳。",
                      [f"最近一輪結果={beat.get('outcome')!r}，時間 {taipei_text(beat.get('at') or beat.get('strategy_heartbeat_at') or beat.get('updated_at'))}"])
    try:
        ledger_text = ctx.remote.read("dev", V11_LEDGER)
    except RemoteFileMissing:                       # 帳本檔要到第一筆成交才會建立（TradeLedger 不預先建檔）：沒有檔案＝還沒有成交，是正常的等待，不是檢查壞了（PR #349 審閱 BLOCK-349-01）
        ledger_text = ""
    trades = [e for e in jsonl(ledger_text) if e.get("event_type") in _TRADE_TYPES and not is_test_event(e)]
    if not trades:
        return Result(WAITING, "開發機的 V11 每日單元正常走完，但還沒有任何成交（可能是熊市空手、或測試網走不到空單）。",
                      [f"心跳：{taipei(beat_at)}（台北）結果 ok"])
    try:
        status = load_json(ctx.remote, "dev", V11_LEDGER_STATUS)
    except RemoteFileMissing:                       # 第一筆成交之後、reconcile-compare 第一次寫出狀態檔之前（最久約 15 分鐘）
        return Result(WAITING, "開發機 V11 已有成交，但對帳狀態檔還沒產生（對帳單元每 15 分鐘寫一次）。")
    checked = parse_time(status.get("checked_at"))
    if not _fresh(checked, ctx.now, 90):
        raise RemoteError(f"開發機 V11 的對帳狀態太舊，判斷不了（檢查時間 {taipei_text(status.get('checked_at'))}）")
    value = status.get("value")
    if value == "DIVERGED":
        return Result(FAILED, "開發機 V11 有成交，帳本對交易所對帳是 DIVERGED。", [f"對帳：{status.get('note')}（{taipei(checked)} 台北）"], key="diverged")
    if value != "RECONCILED":
        return Result(WAITING, f"開發機 V11 有成交，帳本對交易所對帳是 {value}（可能還在寬限期，或帳本有資料品質問題）。", [f"對帳：{status.get('note')}（{taipei(checked)} 台北）"])
    return Result(OBSERVED, "開發機 V11 在測試網完整走完一個日循環：每日單元正常、有成交、帳本對交易所對帳一致、沒有安全暫停。",
                  [f"{len(trades)} 筆成交列；每日單元心跳 {taipei(beat_at)}（台北）；對帳（{taipei(checked)} 台北）：{status.get('note')}",
                   "機械的部分到此為止；請人看：Google 表『競賽策略・流星版』分頁（開發機接收端）、幣安測試網介面的持倉與條件單、勝者有測試網永續時是否真的開過空單。"],
                  needs_human=True, key="cycle-ok")   # 固定值：成交列再增加（演練、真實訊號）不該讓已結案的里程碑重新通知；沿用 f-71：ack 過的同一結果從 WAITING 回來也不再通知（這個里程碑整個生命週期只通知到 ack 為止）


_X5B_BASELINE = datetime(2026, 10, 18, 8, 0, tzinfo=timezone.utc)   # 台北 16:00: after the hand-made duplicate-send tests of that day


def _own_dev_crypto_trades(events: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(entries, stop closes) the dev crypto strategy made by itself after the baseline: an ``entry_signal`` testnet entry,
    and the native-stop close of one of those trades.  Hand-made test rows (``x5b_test``) and old trades never count."""
    after = [e for e in events if (parse_time(e.get("event_time")) or _X5B_BASELINE) > _X5B_BASELINE
             and str(e.get("execution_mode") or "").upper() == "DEMO"]
    entries = [e for e in after if e.get("event_type") == "trade_open" and e.get("source") == "entry_signal"]
    own = {e.get("trade_id") for e in entries}
    stops = [e for e in after if e.get("event_type") == "trade_close" and str(e.get("source") or "").startswith("native_stop")
             and e.get("trade_id") in own]
    return entries, stops


def _number(value: Any) -> float | None:
    try:
        number = float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return number if number is not None and math.isfinite(number) else None


def _side(value: Any) -> str | None:
    text = str(value or "").lower()
    return "short" if text in ("short", "sell") else "long" if text in ("long", "buy") else None


def _stop_memory(previous: Mapping[str, Any]) -> tuple[dict[str, list[str]], dict[str, float], dict[str, str]]:
    """The stop-order ids seen per trade, the last stop price and the last order id, as stored by the previous run."""
    seen = {k: list(v) for k, v in dict(previous.get("stops") or {}).items()}
    prices = {k: float(v) for k, v in dict(previous.get("prices") or {}).items()}
    last_ids = {k: str(v) for k, v in dict(previous.get("last_ids") or {}).items()}
    return seen, prices, last_ids


def _follow_stop(previous: Mapping[str, Any], state: Mapping[str, Any], entries: list[dict[str, Any]]
                 ) -> tuple[dict[str, list[str]], dict[str, float], dict[str, str]]:
    """Follow the open trade's native stop between two runs: a move is not ledgered, it shows only as a new
    ``stop_plan_order_id`` in the strategy's state file.  Only the strategy tightening its stop (a short's goes down, a long's
    up, against the price of the previous run) counts as a move; a changed id with the same or a looser price is somebody
    else's order and only resets the baseline (the 10/20 dry-run accident).  Only trades in ``entries`` are kept."""
    seen, prices, last_ids = _stop_memory(previous)
    trade, order = state.get("trade_id"), state.get("stop_plan_order_id")
    if trade and order is not None:
        trade, order = str(trade), str(order)
        ids = seen.setdefault(trade, [])
        price = _number(state.get("active_stop_price"))
        if order != last_ids.get(trade):
            side = next((_side(e.get("side")) for e in reversed(entries) if str(e.get("trade_id")) == trade), None)
            tightened = (price is not None and trade in prices and side is not None
                         and (price < prices[trade] if side == "short" else price > prices[trade]))
            if order not in ids and (not ids or tightened):
                ids.append(order)
            last_ids[trade] = order
        if price is not None:
            prices[trade] = price                     # every run, so an unchanged id with a new price moves the baseline too
    own_trades = {e.get("trade_id") for e in entries}
    seen = {t: ids for t, ids in seen.items() if t in own_trades}      # nothing else is ever looked at, so nothing else is kept
    prices = {t: v for t, v in prices.items() if t in own_trades}
    last_ids = {t: v for t, v in last_ids.items() if t in own_trades}
    return seen, prices, last_ids


def check_dev_crypto_x5b(ctx: Context) -> Result:
    """x5b: what the dev host's crypto strategy has to do by itself before the last testnet checks can run --
    open a position on a signal, move its stop (cancel the old order, place a new one), and get stopped out.

    Nothing here closes the item: the clean take-over test and the checks of ledger, sheet and ids need a person (and the
    user's per-item authorisation).  A move is seen as a changed ``stop_plan_order_id`` of the same trade between two runs
    (the move is not ledgered) together with a stop price that tightened (down for a short, up for a long); a changed id with an
    equal or looser price is somebody else's order and only resets the baseline.  A move and the close between two 30-minute
    runs can be missed, and so can a stranger's order that happens to tighten the stop."""
    events = list(jsonl(ctx.remote.read("dev", audit("mycrypto", "trading_ledger.jsonl"))))
    entries, stops = _own_dev_crypto_trades(events)
    if not entries:
        seen, prices, last_ids = _stop_memory(ctx.previous)
        return Result(WAITING, "開發機加密策略還沒有因進場訊號而下的測試網單。", extra={"stops": seen, "prices": prices, "last_ids": last_ids})
    try:
        state = load_json(ctx.remote, "dev", f"/opt/{REPOS['mycrypto']}/state/state.json")
    except RemoteFileMissing:
        state = {}                                    # flat: the strategy has no state file; nothing to learn about a stop
    seen, prices, last_ids = _follow_stop(ctx.previous, state, entries)
    moved = sorted(t for t, ids in seen.items() if len(ids) >= 2)
    last = max(parse_time(e["event_time"]) for e in entries)
    status = load_json(ctx.remote, "dev", audit("mycrypto", "google_reconcile_status.json"))
    if reconcile_covers(status, last, ctx.now) == "diverged":
        return Result(FAILED, "開發機加密策略有依訊號的進場，過了寬限之後 Google 表對帳仍對不上。", [f"對帳：{status.get('note')}"],
                      extra={"stops": seen, "prices": prices, "last_ids": last_ids})
    stages = ["entry"] + (["move"] if moved else []) + (["stop"] if stops else [])
    done = len(stages) == 3
    summary = ("開發機加密策略依訊號進場、移動停損撤舊再掛、停損也觸發過了：x5b 的三項都觀察到，可以逐項查證。" if done else
               "開發機加密策略已依訊號進場，可以開始 x5b 測試（乾淨接手要你逐項授權）；" +
               ("停損已移動過、" if moved else "還沒看到停損移動、") + ("停損已觸發。" if stops else "停損還沒觸發。"))
    evidence = [f"{len(entries)} 筆進場；最近 {taipei(last)}（台北）；trade_id {entries[-1].get('trade_id')}",
                f"停損單號變動：{', '.join(f'{t}={len(seen[t])} 個' for t in moved) or '尚無'}",
                f"停損觸發的平倉：{', '.join(str(e.get('trade_id'))[:8] for e in stops) or '尚無'}"]
    return Result(OBSERVED, summary, evidence, needs_human=True,
                  key="|".join([*stages, *sorted(str(e.get("trade_id")) for e in entries)]), extra={"stops": seen, "prices": prices, "last_ids": last_ids})


_NOTICE_LINE = re.compile(r"notices=(\d+) attempted=(\d+) sent=(\d+) consecutive_send_failures=(\d+)")
# --- f-70: "AI check" items turned into automatic checks (batch 1) -----------------------------------------------

#: A streak must be this long before "stable for days" is announced.  72 hours (2026-10-24, default; adjustable here).
STABLE_STREAK = timedelta(hours=72)
HEALTH_PUBLISH_FRESH_MINUTES = 25         # the publisher runs every 10 minutes
#: A streak is only continuous if the run before this one also saw both publishers healthy no more than this long ago (the
#: detector runs every 30 minutes).  A run that could not read, an unreadable file or a detector that was down in between
#: all leave a longer gap -- ``run_checks`` keeps a failed run's ``extra``, so the gap is what ends the streak (review of #304).
STREAK_MAX_GAP = timedelta(minutes=45)


def _health_publish(ctx: Context, host: str) -> tuple[bool, str, int]:
    """(healthy, sentence, consecutive_failures) of one host's health-reading publisher."""
    state = load_json(ctx.remote, host, HEALTH_PUBLISH_STATE)
    failures = state.get("consecutive_failures")
    if isinstance(failures, bool) or not isinstance(failures, int) or failures < 0:
        raise RemoteError(f"{host}: health-publish-state 的 consecutive_failures 讀不懂：{failures!r}")
    success = parse_time(state.get("last_success_at"))
    name = "A1" if host == "a1" else "開發機"
    fresh = _fresh(success, ctx.now, HEALTH_PUBLISH_FRESH_MINUTES)
    sentence = f"{name}：連續失敗 {failures} 次、最近成功 {taipei_text(state.get('last_success_at'))}"
    return failures == 0 and fresh, sentence, failures


def _streak(ctx: Context) -> tuple[datetime, timedelta, dict[str, str]]:
    """(streak start, how long it has held, the ``extra`` to store) for a run that saw everything healthy.  The streak
    restarts when there is no earlier healthy run or the previous one is more than ``STREAK_MAX_GAP`` old (see there)."""
    since = parse_time((ctx.previous or {}).get("healthy_since"))
    last_seen = parse_time((ctx.previous or {}).get("last_seen"))
    if since is None or last_seen is None or not timedelta(0) <= ctx.now - last_seen <= STREAK_MAX_GAP:
        since = ctx.now            # no earlier healthy run, or an unobserved stretch in between: the streak starts again
    extra = {"healthy_since": since.isoformat(timespec="seconds"), "last_seen": ctx.now.isoformat(timespec="seconds")}
    return since, ctx.now - since, extra


def check_health_publish(ctx: Context) -> Result:
    """f-45: both hosts' health-reading publishers have been healthy for ``STABLE_STREAK`` in a row.

    Healthy = ``consecutive_failures`` is 0 and ``last_success_at`` is within 25 minutes.  The streak starts at the first run that
    saw both hosts healthy (it cannot see the past) and restarts from zero whenever either one is not -- and also whenever the
    previous healthy run is more than ``STREAK_MAX_GAP`` old, i.e. when a run in between could not read (an error keeps the
    stored ``extra``, so the gap is what ends the streak).  Three failures in a row on a host is ``failed``.  A file that cannot
    be read is an error, never a quiet pass."""
    results = {host: _health_publish(ctx, host) for host in ("a1", "dev")}
    sentences = [results[h][1] for h in ("a1", "dev")]
    broken = [h for h in ("a1", "dev") if results[h][2] >= 3]
    if broken:
        return Result(FAILED, "維運讀數發布單元連續失敗 3 次以上。", sentences, key="failing-" + "-".join(broken))
    if not all(results[h][0] for h in results):
        return Result(WAITING, "維運讀數發布單元現在不是兩台都正常，穩定天數重新算。", sentences)
    since, held, extra = _streak(ctx)
    hours = int(held.total_seconds() // 3600)
    if held >= STABLE_STREAK:
        return Result(OBSERVED, f"維運讀數發布單元兩台都已連續正常 {hours} 小時，可以結案（登記冊面板的分頁是否被標過期，另看一眼頁面）。",
                      sentences + [f"從 {taipei(since)}（台北）起每一輪偵測都看到兩台正常"], closable=True, key="stable", extra=extra)
    return Result(WAITING, f"維運讀數發布單元兩台都正常，已連續 {hours} 小時（滿 {int(STABLE_STREAK.total_seconds() // 3600)} 小時通知）。",
                  sentences, extra=extra)


def check_dust_convert(ctx: Context) -> Result:
    """f-66: the first real dust conversion of the competition strategy, and whether it came out right.

    Reads the competition ledger (``capital_flow`` rows of kind ``dust_convert_out`` per coin and ``dust_convert_in`` for the USDT,
    LIVE only) and the strategy day's attempt record.  ``needs_review`` / ``failed`` is ``failed`` (told once per day and status).
    ``partial`` (some coins converted, then an error) and a ``converting`` record older than 30 minutes (the run died mid-way, the
    result is unknown) are ``failed`` too.  Rows plus ``done`` plus a fresh RECONCILED after them is ``observed`` -- but comparing
    with Binance's own conversion record (the tranId in the row's note) is something only the operator can do, so it stays
    ``needs_human``."""
    try:
        attempt = load_json(ctx.remote, "a1", DUST_ATTEMPT_PATH)
    except RemoteFileMissing:
        attempt = {}
    status = str(attempt.get("status") or "")
    started = parse_time(attempt.get("at"))
    stuck = status == "converting" and started is not None and ctx.now - started > timedelta(minutes=30)
    if status in ("needs_review", "failed", "partial") or stuck:
        return Result(FAILED, f"競賽策略的粉塵轉換結果不明或失敗（策略日 {attempt.get('day')}，狀態 {status}），要人工核對（見 docs/dust-convert.md）。",
                      [f"說明：{str(attempt.get('detail'))[:200]}", f"記錄時間 {taipei_text(attempt.get('at'))}"], key=f"{attempt.get('day')}-{status}")
    rows = [e for e in jsonl(ctx.remote.read("a1", audit("btc-competition", "trading_ledger.jsonl")))
            if e.get("event_type") == "capital_flow" and e.get("kind") in ("dust_convert_out", "dust_convert_in")
            and str(e.get("execution_mode") or "").upper() == "LIVE" and not is_test_event(e)]
    if not rows:
        extra = f"（最近一次嘗試：策略日 {attempt.get('day')}，{status}）" if status else ""
        return Result(WAITING, "競賽策略還沒有真實的粉塵轉換。" + extra)
    outs = [e for e in rows if e["kind"] == "dust_convert_out"]
    ins = [e for e in rows if e["kind"] == "dust_convert_in"]
    last = max(parse_time(e.get("event_time")) or datetime.min.replace(tzinfo=timezone.utc) for e in rows)
    ledger = load_json(ctx.remote, "a1", audit("btc-competition", "ledger_status.json"))
    verdict = reconcile_covers(ledger, last, ctx.now)
    evidence = [f"轉出 {len(outs)} 列（{', '.join(sorted({str(e.get('asset')) for e in outs}))}）、轉入 {len(ins)} 列；最近 {taipei(last)}（台北）",
                f"策略日 {attempt.get('day')} 的嘗試狀態：{status or '（沒有記錄）'}；對帳：{ledger.get('value')}"]
    if verdict == "diverged":
        return Result(FAILED, "競賽策略粉塵轉換後帳本對交易所對帳對不上。", evidence, key=f"diverged-{len(rows)}")
    if verdict != "covered" or status != "done" or not outs or not ins:
        return Result(WAITING, "競賽策略有粉塵轉換的帳本列，等狀態變 done 與轉換後的對帳。", evidence)
    if "PAXG" in {str(e.get("asset")) for e in outs}:
        evidence.append("轉出含 PAXG：代表幣安的小額轉換收 PAXG（f-81 的未解項可結案）")
    return Result(OBSERVED, "競賽策略完成第一次真實的粉塵轉換：機器查到帳本列、狀態 done、對帳一致；請對照幣安 App 的小額資產轉換紀錄與備註裡的 tranId。",
                  evidence, needs_human=True, key=f"{len(outs)}-{len(ins)}")


#: R033 was deployed on A1 with its switch off (2026-10-31 16:23 Taipei); no PAXG fill can predate it.
PAXG_DEPLOYED = datetime(2026, 10, 31, 8, 0, tzinfo=timezone.utc)


def check_competition_paxg(ctx: Context) -> Result:
    """R033 P4: the first real PAXGUSDT fills of the competition strategy on A1, and whether the Google sheet took them.

    Reads the competition ledger (LIVE ``spot_fill`` rows of ``PAXGUSDT``) and the ledger-vs-sheet reconcile.  The machine can say
    that the fills are in the ledger and that the sheet agrees with the ledger; whether the sheet receiver wrote the PAXGUSDT row
    the way a human expects (symbol, amount, price against the Binance app) and whether the app's PAXG balance matches is
    something only the operator can look at, so a good result is ``observed`` with ``needs_human`` (never closable).  A reconcile
    that stays DIVERGED after the grace is ``failed``: the sheet receiver may not accept the PAXGUSDT symbol."""
    events = jsonl(ctx.remote.read("a1", audit("btc-competition", "trading_ledger.jsonl")))
    fills = [e for e in _trades_after(events, PAXG_DEPLOYED, ("spot_fill",))
             if e.get("symbol") == "PAXGUSDT" and e.get("execution_mode") == "LIVE" and not is_test_event(e)]
    if not fills:
        return Result(WAITING, "競賽策略（A1）還沒有 PAXG 成交（R033 開關還沒啟用，或 PAXG 指標還沒開）。")
    status = load_json(ctx.remote, "a1", audit("btc-competition", "google_reconcile_status.json"))
    times = [parse_time(f["event_time"]) for f in fills]
    first, last = min(times), max(times)
    verdict = reconcile_covers(status, last, ctx.now)
    buys = sum(1 for f in fills if f.get("side") == "BUY")
    facts = f"{len(fills)} 筆 PAXGUSDT 成交（買 {buys}、賣 {len(fills) - buys}），第一筆 {taipei(first)}、最近 {taipei(last)}（台北）"
    if verdict == "diverged":
        return Result(FAILED, "A1 競賽策略有 PAXG 成交，過了寬限之後 Google 表對帳仍對不上：Google 表接收端可能沒收下 PAXGUSDT。",
                      [facts, f"對帳（{taipei_text(status.get('checked_at'))}）：{status.get('note')}"], key=f"diverged-{len(fills)}")
    if verdict != "covered":
        return Result(WAITING, "A1 競賽策略有 PAXG 成交，等成交寬限期過後的 Google 表對帳。",
                      [facts, f"對帳={status.get('value')}，檢查時間 {taipei_text(status.get('checked_at'))}"])
    return Result(OBSERVED, "A1 競賽策略出現第一批 PAXG 成交（R033）：機器查到帳本有 PAXGUSDT 成交、Google 表對帳一致；"
                  "Google 表接收端有沒有把 PAXGUSDT 寫對，只有你能看。",
                  [f"機器查到：{facts}；Google 表對帳 RECONCILED",
                   "請你確認①：打開 Google 表「AI自動程式交易紀錄」的「競賽策略」分頁，找 PAXGUSDT 的列，數量與價格要和幣安 App 的成交紀錄一致",
                   "請你確認②：幣安 App 現貨的 PAXG 數量，要和 LINE 查詢顯示的持倉一致",
                   "兩項都對就告訴我；有不對的請說哪一項，我先查原因，需要關閉開關（BTC_COMP_PAXG）會再問你"],
                  needs_human=True, key=taipei(first))


# --- f-70 batch 2: A1 stability, f-63 one entry a day, x5 stop, f-38 -----------------------------------------------------

#: When A1's crypto strategy was reopened with the f-63 fix (2026-10-23 16:22 Taipei); nothing before it counts for f-63 / x5.
CRYPTO_REOPENED = datetime(2026, 10, 23, 8, 22, tzinfo=timezone.utc)
OPS_READING_FRESH_MINUTES = 90            # ops-notify polls every 10 minutes; the slowest reading (export, google) is a few polls old
_HEALTHY_VALUES = frozenset({"OK", "RECONCILED", "HEALTHY"})
#: 舊趨勢策略 2026-11-18 在 A1 下線（進度頁 4.1）：維運通知的 seykota 目標關掉（OPS_NOTIFY_SEYKOTA_AUDIT=off），不再有讀數。
#: 穩定檢查只看還在運作的三支策略與主機；seykota 留在 REPOS 是因為登記冊 sources 與部署複本比對仍用它的名稱。
_RETIRED_A1_STRATEGIES = frozenset({"seykota"})
_ACTIVE_A1_STRATEGIES = tuple(k for k in REPOS if k not in _RETIRED_A1_STRATEGIES)
_STABLE_TARGETS = _ACTIVE_A1_STRATEGIES + ("host",)
_STRATEGY_AXES = ("runtime", "ledger", "google", "export", "units")
#: Every reading the stability check needs: five axes per running strategy and the host clock (16 in all).
REQUIRED_READINGS = tuple(f"{t}:{a}" for t in _ACTIVE_A1_STRATEGIES for a in _STRATEGY_AXES) + ("host:clock",)
#: The only axis that has no ``checked_at`` by design (ops-notify's units axis is a systemctl look at the moment of the poll).
#: Every other required reading must carry a parseable, fresh ``checked_at``; this one is judged by the others being fresh.
_NO_TIMESTAMP_AXES = frozenset({"units"})


def _ops_readings(ctx: Context) -> dict[str, Mapping[str, Any]]:
    """The 16 ``REQUIRED_READINGS`` from ops-notify's state file on A1.  A missing reading, a reading that is not an object, a
    missing / unparseable / stale ``checked_at`` (except on the units axis) is an error: ops-notify itself is then not looking,
    and an unobservable state is never a quiet pass (review of #306)."""
    state = load_json(ctx.remote, "a1", "/var/lib/ops-notify/state.json")
    missing = [k for k in REQUIRED_READINGS if not isinstance(state.get(k), Mapping)]
    if missing:
        raise RemoteError(f"ops-notify 狀態檔缺少 {len(missing)} 個必要讀數：{', '.join(missing[:6])}")
    for key in REQUIRED_READINGS:
        raw = state[key].get("checked_at")
        if key.partition(":")[2] in _NO_TIMESTAMP_AXES and raw is None:
            continue
        if not _fresh(parse_time(raw), ctx.now, OPS_READING_FRESH_MINUTES):
            raise RemoteError(f"{key} 的檢查時間缺少、讀不懂或太舊，維運通知可能沒在檢查（{taipei_text(raw)}）")
    return {k: state[k] for k in REQUIRED_READINGS}


def check_a1_stable(ctx: Context) -> Result:
    """x8 / f-63 / x5 (third part): A1 has had no unhealthy reading for ``STABLE_STREAK``.

    Reads the readings ops-notify keeps for the three running strategies and the host (runtime HEALTHY, ledger and Google RECONCILED,
    export / units / clock OK, each with ``severity`` ok).  The streak is ``_streak``'s: it restarts on any unhealthy reading and
    after any stretch no run could see.  This is only what ops-notify watches: that the funding-fee sync exits 0 every 4 hours
    and that no stop price or stop order changed are NOT read here -- say so when closing the items."""
    readings = _ops_readings(ctx)
    # ops-notify reads a strategy whose main unit the operator disabled and stopped as runtime PAUSED (severity ok).  That is
    # not unhealthy -- it must not restart the streak -- but it is no evidence of stability either, so it is named below.
    paused = sorted(k for k, v in readings.items()
                    if k.endswith(":runtime") and v.get("value") == "PAUSED" and v.get("severity") == "ok")
    bad = sorted(k for k, v in readings.items()
                 if v.get("severity") != "ok" or (v.get("value") not in _HEALTHY_VALUES and k not in paused))
    evidence = [f"{len(readings)} 個必要讀數（三支策略各 5 項＋主機時鐘）全部讀到且新鮮"]
    paused_names = "、".join(k.partition(":")[0] for k in paused)
    if paused:
        evidence.append(f"暫停中的策略（運行狀態 PAUSED，不算穩定證據）：{paused_names}")
    # Who the wording below speaks for: with a strategy paused on purpose, only the running ones are vouched for.
    scope = f"A1 運行中的策略與主機（不含暫停中的 {paused_names}）" if paused else "A1 三支策略與主機"
    scope_note = f"；暫停中的 {paused_names} 沒有被驗證，結案只對運行中的策略有效" if paused else ""
    if bad:
        return Result(WAITING, "A1 現在有讀數不正常，穩定時間重新算：" + "、".join(f"{k}={readings[k].get('value')}" for k in bad[:5]) + "。", evidence)
    since, held, extra = _streak(ctx)
    hours = int(held.total_seconds() // 3600)
    if held >= STABLE_STREAK:
        return Result(OBSERVED, f"{scope}的讀數已連續正常 {hours} 小時{scope_note}。這只涵蓋維運通知看的項目；資金費同步每 4 小時 exit 0、"
                      "停損價與停損單不變，我結案前會另外到主機查。",
                      evidence + [f"從 {taipei(since)}（台北）起每一輪偵測都看到全部正常"], closable=True, key="stable", extra=extra)
    return Result(WAITING, f"{scope}的讀數全部正常，已連續 {hours} 小時（滿 {int(STABLE_STREAK.total_seconds() // 3600)} 小時通知）{scope_note}。", evidence, extra=extra)


def _live_crypto_entries(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e.get("event_type") == "trade_open" and e.get("source") == "entry_signal"
            and str(e.get("execution_mode") or "").upper() == "LIVE" and parse_time(e.get("event_time"))]


def check_crypto_one_entry_a_day(ctx: Context) -> Result:
    """f-63: A1's crypto strategy enters at most once per UTC day (the 10/22 same-day re-entry must not come back).

    A day with entries of two different trades is ``failed`` at once.  Closable only when an entry made after the reopening
    lies on a UTC day that is over and held exactly one entry -- the strategy then lived through a UTC midnight (the daily-candle
    judgement) with the fix.  Entries before the reopening never count."""
    events = list(jsonl(ctx.remote.read("a1", audit("mycrypto", "trading_ledger.jsonl"))))
    entries = [e for e in _live_crypto_entries(events) if parse_time(e["event_time"]) > CRYPTO_REOPENED]
    closes = [e for e in events if e.get("event_type") == "trade_close" and str(e.get("execution_mode") or "").upper() == "LIVE"
              and (parse_time(e.get("event_time")) or CRYPTO_REOPENED) > CRYPTO_REOPENED]
    days: dict[str, set[str]] = {}
    for entry in entries:
        days.setdefault(parse_time(entry["event_time"]).strftime("%Y-%m-%d"), set()).add(str(entry.get("trade_id")))
    twice = sorted(d for d, trades in days.items() if len(trades) > 1)
    if twice:
        return Result(FAILED, "A1 加密策略在同一個 UTC 日進場超過一次（f-63 的修法沒擋住）。",
                      [f"{d}（UTC）：{len(days[d])} 筆進場，trade_id {', '.join(sorted(t[:8] for t in days[d]))}" for d in twice], key=",".join(twice))
    today = ctx.now.strftime("%Y-%m-%d")
    over = sorted(d for d in days if d < today)
    if not entries:
        return Result(WAITING, "A1 加密策略自 f-63 重開後還沒有新的進場。")
    close_days = {parse_time(e["event_time"]).strftime("%Y-%m-%d") for e in closes}
    evidence = [f"重開後進場 {len(entries)} 筆，落在 {len(days)} 個 UTC 日（{', '.join(sorted(days))}），每天只有一筆",
                "其中有出場的日子：" + (", ".join(sorted(close_days & set(days))) or "（沒有，還沒測到出場後同日再進場的情形）")]
    if not over:
        return Result(WAITING, "A1 加密策略重開後有進場，但進場那天（UTC）還沒結束，等過了 UTC 午夜才能確認同一天只進一次。", evidence)
    return Result(OBSERVED, "A1 加密策略重開後，已有 UTC 日結束且當天只進場一次。", evidence, closable=True, key=",".join(over))


def check_crypto_stop(ctx: Context) -> Result:
    """x5 (first two parts): on A1 the crypto stop really triggers, and the stop is moved by cancel-and-place.

    A trigger is a LIVE ``trade_close`` whose ``source`` starts with ``native_stop`` after the reopening; it is only counted once the
    ledger-vs-exchange check after it (past its grace) says RECONCILED -- ``DIVERGED`` is ``failed``.  A move is seen as the dev
    check sees it (``_follow_stop``: a tightened stop with a new order id, between two runs; a move and the close inside one 30-minute
    gap are missed).  That the old order was cancelled and the new one placed WITHOUT a gap cannot be seen from these files, so this
    check never closes: it says what it saw, and the gap is looked at on the exchange when the item is closed."""
    events = list(jsonl(ctx.remote.read("a1", audit("mycrypto", "trading_ledger.jsonl"))))
    entries = _live_crypto_entries(events)
    stops = [e for e in events if e.get("event_type") == "trade_close" and str(e.get("source") or "").startswith("native_stop")
             and str(e.get("execution_mode") or "").upper() == "LIVE" and (parse_time(e.get("event_time")) or CRYPTO_REOPENED) > CRYPTO_REOPENED]
    try:
        state = load_json(ctx.remote, "a1", f"/opt/{REPOS['mycrypto']}/state/state.json")
    except RemoteFileMissing:
        state = {}                                    # flat: no state file, so no stop to follow
    seen, prices, last_ids = _follow_stop(ctx.previous, state, entries)
    extra = {"stops": seen, "prices": prices, "last_ids": last_ids}
    moved = sorted(t for t, ids in seen.items() if len(ids) >= 2)
    stop_ok = False
    if stops:
        last = max(parse_time(e["event_time"]) for e in stops)
        verdict = reconcile_covers(load_json(ctx.remote, "a1", audit("mycrypto", "ledger_status.json")), last, ctx.now)
        if verdict == "diverged":
            return Result(FAILED, "A1 加密策略的停損觸發後，帳本對交易所對帳對不上。",
                          [f"停損平倉 {len(stops)} 筆，最近 {taipei(last)}（台北）"], key=f"diverged:{len(stops)}", extra=extra)
        stop_ok = verdict == "covered"
    if not moved and not stop_ok:
        return Result(WAITING, "A1 加密策略重開後還沒看到移動停損，也還沒有（對帳確認過的）停損觸發。", extra=extra)
    summary = ("A1 加密策略" + ("移動停損了（停損單號換新、價格收緊）" if moved else "還沒看到移動停損") + "；"
               + ("停損觸發並已對帳一致" if stop_ok else "停損還沒觸發") + "。撤舊再掛有沒有空窗，檔案看不出來，要到交易所查。")
    evidence = [f"停損單號變動：{', '.join(f'{t[:8]}={len(seen[t])} 個' for t in moved) or '尚無'}",
                f"停損平倉：{', '.join(str(e.get('trade_id'))[:8] for e in stops) or '尚無'}"]
    return Result(OBSERVED, summary, evidence, needs_human=True, key="|".join([*(["move"] if moved else []), *(["stop"] if stop_ok else [])]), extra=extra)


#: ops-notify's export timer runs every minute and ops-notify polls every 10 minutes: a notice should be out within ~11.
EXPORT_NOTICE_LATENCY = timedelta(minutes=15)
#: ops-notify forgets a delivered id this long after it was sent (export_relay.py: "kept for window_days + 7 days (at least 14)").  An event older than
#: this with no delivery record is NOT evidence of a missed notice: the record may simply have been pruned (2026-11-11: f-38 and f-35/f-37 flipped
#: from closed to failed exactly 14 days after the 10-28 event, while ops-notify had sent nothing new).
DELIVERY_RECORD_RETENTION = timedelta(days=14)
_PROVEN_KEEP = 50


def _proven_before(previous: Mapping[str, Any]) -> dict[str, str]:
    """Event ids whose delivery record this check itself SAW (first message out, on time) in an earlier run, with that record's time.
    Kept in the check's own ``extra`` so that, once ops-notify prunes the record, an event that was proven can be told apart from one that never was."""
    return {str(k): str(v) for k, v in dict((previous or {}).get("proven") or {}).items()}


def _proven_extra(proven: Mapping[str, str]) -> dict[str, Any]:
    keep = dict(sorted(proven.items(), key=lambda kv: kv[1])[-_PROVEN_KEEP:])
    return {"proven": keep}
_MOMENTUM_REAL_FROM = datetime(2026, 10, 13, 4, 0, tzinfo=timezone.utc)


def check_momentum_halt_notice(ctx: Context) -> Result:
    """f-38: a real R3 event of the momentum strategy reaches the maintenance channel within the export-and-poll time.

    Measures ``recorded_at`` -> ops-notify's ``delivered`` time (at most ``EXPORT_NOTICE_LATENCY``) and that the momentum export
    reading (the refresh timer's output going stale is what it reports) is OK.  The export file's own modification time is not
    read: the delivery latency stands in for "updated within about a minute", and the line says so.  A second message owed and
    not sent for 70 minutes is ``failed`` like in the other strategies' notice check."""
    events = [(k, e) for k, e in _real_events(ctx, _MOMENTUM_REAL_FROM, tiers={"R3"}) if k == "momentum"]
    proven_before = _proven_before(ctx.previous)
    if not events:
        return Result(WAITING, "A1 動能策略還沒有真實的 R3 事件（安全暫停）。", extra=_proven_extra(proven_before))
    state = load_json(ctx.remote, "a1", "/var/lib/ops-notify/state.json")
    exported = state.get("_export") if isinstance(state.get("_export"), Mapping) else {}
    target = exported.get("momentum") if isinstance(exported.get("momentum"), Mapping) else {}
    export_reading = state.get("momentum:export")
    if not isinstance(export_reading, Mapping) or not isinstance(export_reading.get("severity"), str):
        raise RemoteError("ops-notify 狀態檔沒有 momentum:export 的讀數（或沒有 severity），判斷不了匯出檔軸是否正常")
    baseline = parse_time(target.get("baseline_at"))
    evidence, late, unsent, unproven, unproven_aged = [], [], [], [], []
    proven = dict(proven_before)
    for _, event in events[:5]:
        at, event_id = parse_time(event.get("recorded_at")), event.get("event_id")
        sent = parse_time((target.get("delivered") or {}).get(event_id))
        label = f"動能策略 {event.get('code')}（事件 {taipei(at)} 台北）"
        if sent is not None and baseline is not None and at <= baseline:
            unproven.append(label)
            evidence.append(label + "；早於維運通知建立基準，送出紀錄只是略過標記")
        elif sent is None and ctx.now - at > DELIVERY_RECORD_RETENTION and str(event_id) in proven_before:
            evidence.append(label + f"；先前已查到送出紀錄（{proven_before[str(event_id)]}），現在紀錄超過維運通知的保留期限（14 天）被清掉")
        elif sent is None and ctx.now - at > DELIVERY_RECORD_RETENTION:
            unproven_aged.append(label)
            evidence.append(label + "；送出紀錄已超過維運通知的保留期限（14 天）被清掉，而且先前沒有查到過送出紀錄，不能證明有送出")
        elif sent is None:
            (late if ctx.now - at > EXPORT_NOTICE_LATENCY else unsent).append(label)
            evidence.append(label + "；維運通知還沒有送出紀錄")
        elif sent - at > EXPORT_NOTICE_LATENCY:
            late.append(label)
            evidence.append(label + f"；事件到送出隔了 {int((sent - at).total_seconds() // 60)} 分鐘（上限 {int(EXPORT_NOTICE_LATENCY.total_seconds() // 60)}）")
        else:
            proven[str(event_id)] = (target.get("delivered") or {}).get(event_id)
            evidence.append(label + f"；事件後 {max(0, int((sent - at).total_seconds() // 60))} 分鐘送出（推定匯出檔約一分鐘內更新，沒有直接讀檔案時間）")
    extra = _proven_extra(proven)
    owed = [str(eid) for _, e in events[:5] if (eid := e.get("event_id")) in (target.get("ai_pending") or {})
            and ctx.now - (parse_time((target.get("ai_pending") or {})[eid]) or ctx.now) > SECOND_MESSAGE_OVERDUE]
    key = str(events[0][1].get("event_id"))
    if export_reading["severity"] != "ok" or late or owed:
        why = "匯出檔軸不正常（刷新計時器可能壞了）" if export_reading["severity"] != "ok" else "維運通知超過預期時間沒送出，或第二則一直送不出去"
        return Result(FAILED, "A1 動能策略的安全暫停通知不如預期：" + why + "。", evidence, key="bad:" + key, extra=extra)
    if unsent:
        return Result(WAITING, "事件已記錄，等維運通知下一輪送出。", evidence, extra=extra)
    if unproven or unproven_aged:
        return Result(OBSERVED, "A1 動能策略出現 R3 事件，但無法從紀錄證明維運通知有送出，請你確認有沒有收到。", evidence, needs_human=True,
                      key="unproven:" + key, extra=extra)
    return Result(OBSERVED, "A1 動能策略的 R3 事件已在預期時間內送出維運通知，匯出檔軸正常。", evidence, closable=True, key=key, extra=extra)


_NOTIFY_FAILURES = re.compile(r"status_ai_send_failed|status_ai_dropped|status_ai_render_failed|reminder_send_failed|reminders_unavailable")
_A1_STATUS_BASELINE = "2026-10-13 04:28:00"   # f-41 deployed to A1 at 台北 12:28


def check_status_alerts(ctx: Context) -> Result:
    """f-23 / f-40 / f-41: the first real status alert on A1.

    Three different things are kept apart: the EVENT (a poll with notices>0), the FIRST message's delivery (the poll's
    sent=attempted and the state file's notified_at) and the SECOND message, whose success ops-notify does not log at all
    (only failures) -- so it is never claimed delivered; the operator confirms it on the phone."""
    base = parse_time(_A1_STATUS_BASELINE.replace(" ", "T") + "+00:00")
    text = ctx.remote.journal("a1", "ops-notify.service", _A1_STATUS_BASELINE)
    real, failures = [], []
    for line in text.splitlines():
        match = _NOTICE_LINE.search(line)
        if match:
            notices, attempted, delivered, consecutive = map(int, match.groups())
            if notices > 0:
                real.append((line[:15], notices, attempted, delivered))
            if delivered < attempted or consecutive > 0:
                failures.append(line.strip()[:160])
        elif _NOTIFY_FAILURES.search(line):
            failures.append(line.strip()[:160])
    if failures:
        return Result(FAILED, "A1 的維運通知有送不出去的紀錄。", failures[:4], key="failures:" + str(len(failures)))
    if not real:
        return Result(WAITING, "A1 自 f-41 部署後還沒有真實的狀態告警。")
    state = load_json(ctx.remote, "a1", "/var/lib/ops-notify/state.json")
    told = sorted((k, v["notified_at"]) for k, v in state.items()
                  if not k.startswith("_") and isinstance(v, Mapping) and (parse_time(v.get("notified_at")) or base) > base)
    first = real[0]
    return Result(OBSERVED, "A1 出現真實的狀態告警。第一則送出有日誌與狀態檔證據；第二則的送達沒有證據，要你在手機確認第二則帶著指令、貼上能跑。",
                  [f"事件：{len(real)} 輪日誌有通知（第一輪 {a1_journal_time(first[0], ctx.now.year)}）",
                   f"第一則：該輪通知 {first[1]}、嘗試 {first[2]}、送出 {first[3]}；" + (
                       "狀態檔送出時間 " + "、".join(f"{k} {taipei_text(t)}" for k, t in told[:3]) if told else "狀態檔已沒有送出時間（可能已恢復清除）"),
                   "第二則：日誌沒有送失敗的紀錄，但成功不會被記錄，所以沒有送達證據"],
                  needs_human=True, key=first[0])


#: ``<target>:<axis>`` of a status alert -> the words the operator sees.  The names are the glossary's / the axes table's.
_TARGET_NAMES = {"momentum": "動能策略", "mycrypto": "加密策略", "seykota": "趨勢策略", "btc-competition": "競賽策略", "host": "主機"}
_AXIS_NAMES = {"ledger": "帳本軸", "google": "Google 表軸", "runtime": "運行狀態軸", "units": "服務單元軸", "export": "匯出檔軸", "clock": "時鐘軸"}
#: axis -> the catalog error(s) its alert is announced under (the runtime axis has two, told apart by the reading's value)
_AXIS_ERRORS = {"ledger": (("ERR-043", "帳本跟交易所對不上"),),
                "google": (("ERR-044", "帳本跟 Google 表對不上"),),
                "runtime": (("ERR-048", "策略停止回報（狀態檔不見或太舊）"), ("ERR-045", "策略出錯或安全暫停")),
                "units": (("ERR-046", "背景服務掛掉"),),
                "export": (("ERR-047", "匯出檔讀不到或太舊"),),
                "clock": (("ERR-049", "主機時鐘同步被關掉"),)}
_RUNTIME_STALE_VALUES = frozenset({"STALE", "UNAVAILABLE"})


def _reminder_errors(axis: str, value: Any) -> str:
    """The error code(s) the alert is announced under: exact when the reading's value is known, otherwise every candidate."""
    options = _AXIS_ERRORS.get(axis)
    if not options:
        return "（沒有對應的錯誤編號）"
    if axis == "runtime" and isinstance(value, str) and value:
        options = options[:1] if value.upper() in _RUNTIME_STALE_VALUES else options[1:]
    return "、".join(f"{code} {title}" for code, title in options) if len(options) == 1 else " 或 ".join(f"{code} {title}" for code, title in options)


def _reminder_due(number: int) -> timedelta:
    """How long after the alert's first notice the ``number``-th reminder is due: every 30 minutes for the first 3 hours
    (reminders 1..6), then every 3 hours (ops_notify.reminders)."""
    return timedelta(minutes=30 * number) if number <= 6 else timedelta(hours=3 * (number - 5))


def _reminder_times(since: datetime | None, count: int) -> str:
    if since is None or count < 1:
        return "（沒有起算時間）"
    return "、".join(f"第 {n} 次 {taipei(since + _reminder_due(n))}" for n in range(1, count + 1))


def check_reminders(ctx: Context) -> Result:
    """f-39: an unresolved status alert is re-sent on Telegram (30 min, then 3 h) and stops when it recovers."""
    state = load_json(ctx.remote, "a1", "/var/lib/ops-notify/state.json")
    reminders = state.get("_reminders") if isinstance(state.get("_reminders"), Mapping) else {}
    seen: dict[str, Any] = dict(ctx.previous.get("seen") or {})
    for key, entry in reminders.items():
        if isinstance(entry, Mapping) and isinstance(entry.get("count"), int):
            old = seen.get(key, {})
            reading = state.get(key) if isinstance(state.get(key), Mapping) else {}
            value = reading.get("value") if reading.get("severity") not in (None, "ok") else old.get("value")
            seen[key] = {"since": entry.get("since"), "max_count": max(entry["count"], old.get("max_count", 0)),
                         "last_at": entry.get("last_at"), "ended": False, "value": value or old.get("value")}
    for key, old in seen.items():
        if key not in reminders:
            old["ended"] = True
    text = ctx.remote.journal("a1", "ops-notify.service", "2026-10-13 02:54:00")
    failures = [l.strip()[:160] for l in text.splitlines() if _NOTIFY_FAILURES.search(l)]
    extra = {"seen": seen}
    if failures:
        return Result(FAILED, "A1 的 Telegram 提醒有送不出去的紀錄。", failures[:4], key="failures:" + str(len(failures)), extra=extra)
    sent = {k: v for k, v in seen.items() if v.get("max_count", 0) >= 1}
    if not sent:
        return Result(WAITING, "A1 還沒有進入持續提醒的告警。", extra=extra)
    ended = [k for k, v in sent.items() if v.get("ended")]
    evidence, codes = [], []
    for key, v in sent.items():
        target, _, axis = key.partition(":")
        name = f"{_TARGET_NAMES.get(target, target)}的{_AXIS_NAMES.get(axis, axis)}"
        errors = _reminder_errors(axis, v.get("value"))
        codes.append(errors.split(" ")[0])
        since = parse_time(v.get("since")) if isinstance(v.get("since"), str) else None
        count = v["max_count"]
        evidence.append(f"{name}（{errors}）：{taipei_text(v.get('since'))}第一次告警（LINE）後，維運通知在 Telegram 重複提醒了 {count} 次，"
                        f"第 {count} 次依排程是 {taipei(since + _reminder_due(count)) if since else '（不明）'}；" + ("策略恢復後已停止提醒。" if v.get("ended") else "目前還在提醒。"))
        evidence.append("你在 Telegram 要找的：標題第一行是「【ERR-0xx】…」、標題尾端帶「｜第 N 次提醒」的訊息，"
                        f"N 應該從 1 排到 {count}（A1 的提醒只發 Telegram）。")
        evidence.append("預期的台北時間（維運通知每 10 分鐘輪詢一次，實際可能晚到 10 分鐘內）：" + _reminder_times(since, count) + "。")
    return Result(OBSERVED, "A1 的持續提醒（" + "、".join(sorted(set(codes))) + "）已送出" + ("，策略恢復後也停了。" if ended else "（還沒恢復，等它恢復才能確認會停）。")
                  + "請對照 Telegram：收到的提醒次數與時間，是否和下面一致。", evidence, needs_human=True,
                  key=",".join(sorted(sent)) + (":ended" if ended else ""), extra=extra)


def _a1_event_logs() -> list[tuple[str, str]]:
    # 舊趨勢策略已在 A1 下線（4.1）：歷史事件檔留在主機不刪，但不再當作觀察對象，免得它的舊事件因送達證據被清掉而誤報（進度頁 f-97）
    return [(key, audit(key, "fleet_event_log.jsonl")) for key in ("momentum", "btc-competition")]


def _real_events(ctx: Context, after: datetime, *, codes: set[str] | None = None, not_codes: set[str] = frozenset(),
                 tiers: set[str] | None = None) -> list[tuple[str, dict[str, Any]]]:
    found = []
    for key, path in _a1_event_logs():
        for event in jsonl(ctx.remote.read("a1", path)):
            moment = parse_time(event.get("recorded_at"))
            if not moment or moment <= after or is_test_event(event):
                continue
            code = str(event.get("code") or "")
            if codes is not None and code not in codes:
                continue
            if code in not_codes or (tiers is not None and event.get("risk_tier") not in tiers):
                continue
            found.append((key, event))
    return found


EVENT_NOTICE_OVERDUE = timedelta(minutes=40)    # ops-notify polls every 10 minutes
SECOND_MESSAGE_OVERDUE = timedelta(minutes=70)


def _strategy_event_result(ctx: Context, events: list[tuple[str, dict[str, Any]]], *, seen: str, ask: str) -> Result:
    """A real strategy event is not 'notified' because it is in the event log: ops-notify's ``_export[...]['delivered']``
    says when the first message went out and ``ai_pending`` that a second one is still owed.  Keeps the three stages apart:
    the event, the delivery evidence, and what only the operator can confirm."""
    state = load_json(ctx.remote, "a1", "/var/lib/ops-notify/state.json")
    exported = state.get("_export") if isinstance(state.get("_export"), Mapping) else {}
    evidence, overdue, undelivered, unproven = [], [], [], []
    proven_before = _proven_before(ctx.previous)
    proven = dict(proven_before)
    for key, event in events[:5]:
        target = exported.get(key) if isinstance(exported.get(key), Mapping) else {}
        delivered = (target.get("delivered") or {}).get(event.get("event_id"))
        owed = (target.get("ai_pending") or {}).get(event.get("event_id"))
        at = parse_time(event.get("recorded_at"))
        baseline = parse_time(target.get("baseline_at"))
        label = f"{LABELS[key]}：{event.get('code')}（事件 {taipei(at)} 台北）"
        if delivered and (baseline is None or at <= baseline):
            # ops-notify marks every notice that already exists when it first sees a target as 'delivered' WITHOUT sending
            # (export_relay.py, to avoid re-sending old notices); such a mark is not evidence that anything went out.
            unproven.append(label)
            evidence.append(label + "；第一則：無法證明有送出（這則事件早於維運通知首次建立基準的時間，"
                                    "送出紀錄是當時的略過標記，不是實際送出）")
        elif not delivered and ctx.now - at > DELIVERY_RECORD_RETENTION:
            # ops-notify prunes delivered ids after DELIVERY_RECORD_RETENTION: no record on an event this old is not a miss, but it is no proof either.
            # A second message that is still owed (``ai_pending`` is kept while the notice is in the export) is judged first: it is its own evidence.
            if owed and ctx.now - (parse_time(owed) or ctx.now) > SECOND_MESSAGE_OVERDUE:
                overdue.append(label)
                evidence.append(label + f"；第二則送失敗重試中，自 {owed} 起（第一則的送出紀錄已超過保留期限被清掉）")
            elif str(event.get("event_id")) in proven_before:
                evidence.append(label + f"；第一則：先前已查到送出紀錄（{proven_before[str(event.get('event_id'))]}），現在紀錄超過保留期限（14 天）被清掉")
            else:
                unproven.append(label)
                evidence.append(label + "；第一則：送出紀錄已超過維運通知的保留期限（14 天）被清掉，而且先前沒有查到過送出紀錄，不能證明有送出")
        elif not delivered:
            (overdue if ctx.now - at > EVENT_NOTICE_OVERDUE else undelivered).append(label)
            evidence.append(label + "；第一則：維運通知還沒有送出紀錄")
        elif owed and ctx.now - (parse_time(owed) or ctx.now) > SECOND_MESSAGE_OVERDUE:
            overdue.append(label)
            evidence.append(label + f"；第二則送失敗重試中，自 {owed} 起")
        else:
            proven[str(event.get("event_id"))] = str(delivered)
            evidence.append(label + f"；第一則已送出（維運通知記錄 {delivered}）" + ("；第二則還在重試" if owed else "；第二則沒有欠送紀錄，但送達要你確認"))
    key = str(events[0][1].get("event_id"))
    extra = _proven_extra(proven)
    if overdue:
        return Result(FAILED, "事件已記錄，但維運通知超過預期時間沒有送出（或第二則一直送不出去）。", evidence, key="overdue:" + key, extra=extra)
    if undelivered:
        return Result(WAITING, "事件已記錄，等維運通知下一輪送出。", evidence, extra=extra)
    if unproven:
        return Result(OBSERVED, seen + "但維運通知有沒有送出無法從紀錄證明，請你確認有沒有收到。", evidence, needs_human=True, key="unproven:" + key, extra=extra)
    return Result(OBSERVED, seen + ask, evidence, needs_human=True, key=key, extra=extra)


def check_pending_expired(ctx: Context) -> Result:
    """f-30: a reconcile marker/batch older than 24 h is announced once (ERR-060 / ERR-061) with usable steps."""
    events = _real_events(ctx, datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc), codes={"LEDGER_PENDING_EXPIRED"})
    if not events:
        return Result(WAITING, "A1 還沒有超過 24 小時沒結清的對帳標記或調倉批次。", extra=_proven_extra(_proven_before(ctx.previous)))
    return _strategy_event_result(ctx, events, seen="A1 出現了「對帳標記超過 24 小時」的通知事件。", ask="請確認通知只來一次、結清步驟可用。")


def check_repair_recurring(ctx: Context) -> Result:
    """g2: the same strategy auto-repaired twice in 7 days -> one 'this keeps happening' notice."""
    events = _real_events(ctx, datetime(2026, 10, 4, 0, 0, tzinfo=timezone.utc), codes={"VERIFIED_CLOSE_REPAIR_RECURRING"})
    if not events:
        return Result(WAITING, "A1 還沒有「自動補寫一直在發生」的通知事件。", extra=_proven_extra(_proven_before(ctx.previous)))
    return _strategy_event_result(ctx, events, seen="A1 出現了「自動補寫一直在發生」的通知事件。", ask="請確認通知內容與只發一次。")


def check_safe_halt_notice(ctx: Context) -> Result:
    """f-35 / f-37: the first real R3 strategy notice on A1 -- its pasted commands must run as written."""
    events = _real_events(ctx, datetime(2026, 10, 13, 4, 0, tzinfo=timezone.utc), tiers={"R3"},
                          not_codes={"LEDGER_PENDING_EXPIRED", "VERIFIED_CLOSE_REPAIR_RECURRING"})
    if not events:
        return Result(WAITING, "A1 自 f-37 部署後還沒有真實的 R3 策略通知。", extra=_proven_extra(_proven_before(ctx.previous)))
    return _strategy_event_result(ctx, events, seen="A1 出現真實的 R3 策略通知。", ask="請照通知步驟貼一次確認指令，確認能跑（只用預覽，不要解除）。")


# --- registry cells waiting for a deployment (phase-sync1) -----------------------------------------------------------

REGISTRY_RELATIVE = "src/trade_alerts/catalog/fleet-rollout-registry.json"


def repos_root() -> Path:
    return Path(os.environ.get("OBSERVATION_WATCH_REPOS_ROOT") or Path.home())


def _git(repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)


def _refresh(repo: Path) -> bool | None:
    """Fetch when the clone has an ``origin``: True = refreshed, False = the fetch failed, None = no origin to fetch.

    Callers decide what a failure means: the registry's own clone must be fresh (a stale ``origin/main`` could be
    missing the very cells this check exists for), while a strategy clone only has to contain the awaited commit,
    which ``cat-file`` and ``merge-base`` check explicitly."""
    if _git(repo, "remote", "get-url", "origin").returncode != 0:
        return None
    return _git(repo, "fetch", "-q", "origin").returncode == 0


_LIFECYCLE_STATES = ("retired",)
_LIFECYCLE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LIFECYCLE_REASON_MAX = 450


def _lifecycle_entry_problem(project: str, entry: Any) -> str | None:
    """Why one ``lifecycle`` entry is not a valid stop declaration (None = valid).  Mirrors ``trade_alerts.rollout_registry._lifecycle_problems``
    -- this script runs alone on A1-dev and cannot import the package, and a stop declaration is what switches monitoring OFF for a strategy,
    so an incomplete one must never count (review of #400)."""
    if project not in REGISTRY_REPOS:
        return f"lifecycle / {project}: 不是已知的策略"
    if not isinstance(entry, Mapping):
        return f"lifecycle / {project}: 不是物件"
    if entry.get("state") not in _LIFECYCLE_STATES:
        return f"lifecycle / {project}: state 要是 {list(_LIFECYCLE_STATES)} 之一，現在是 {entry.get('state')!r}"
    since = entry.get("since")
    try:
        valid_date = isinstance(since, str) and bool(_LIFECYCLE_DATE.fullmatch(since)) and bool(datetime.strptime(since, "%Y-%m-%d"))
    except ValueError:
        valid_date = False
    if not valid_date:
        return f"lifecycle / {project}: since 要是 YYYY-MM-DD 的真實日期，現在是 {since!r}"
    reason = entry.get("reason")
    if not (isinstance(reason, str) and reason.strip()):
        return f"lifecycle / {project}: 缺 reason（為什麼停、誰接手）"
    if len(reason) > _LIFECYCLE_REASON_MAX:
        return f"lifecycle / {project}: reason 有 {len(reason)} 字，上限 {_LIFECYCLE_REASON_MAX}"
    return None


def lifecycle_problems(registry: Mapping[str, Any]) -> list[str]:
    """Every way the registry's ``lifecycle`` is not usable as a stop declaration; empty = absent or fully valid."""
    lifecycle = registry.get("lifecycle")
    if lifecycle is None:
        return []
    if not isinstance(lifecycle, Mapping):
        return ["lifecycle 要是物件 {專案: {state, since, reason}}"]
    problems = [problem for project, entry in lifecycle.items() if (problem := _lifecycle_entry_problem(project, entry))]
    if not problems and len(lifecycle) >= len(REGISTRY_REPOS):
        problems.append("lifecycle: 至少要有一支策略維持運作")
    return problems


def retired_projects(registry: Mapping[str, Any]) -> frozenset[str]:
    """Strategies the registry validly marks ``lifecycle.<project>.state == "retired"`` (stopped; their code may be gone from A1).  The registry
    checks skip them: a retired strategy's cells stay as history, but there is nothing on A1 to compare them with.  Stopping a strategy or
    replacing it with a new one is a registry edit (``lifecycle``), never a change to this script.  An INCOMPLETE entry (no ``since`` /
    ``reason``, unknown state or project) is not a stop declaration and never counts here; ``_load_registry`` additionally refuses a registry whose
    lifecycle is not fully valid, so a malformed entry cannot silence a running strategy.  Mirrors ``trade_alerts.rollout_registry.retired_projects``."""
    lifecycle = registry.get("lifecycle")
    if not isinstance(lifecycle, Mapping):
        return frozenset()
    return frozenset(project for project, entry in lifecycle.items() if _lifecycle_entry_problem(project, entry) is None)


def awaiting_cells(registry: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """``(cell label, strategy key, commit)`` for every pending or built (done on development, not live) cell that names the commit it waits for."""
    cells = []
    for capability in registry.get("capabilities") or []:
        for project, status in (capability.get("status") or {}).items():
            if status.get("state") in ("pending", "built") and status.get("awaits_commit"):
                cells.append((f"能力 {capability['id']} / {project}", project, status["awaits_commit"]))
    for row in registry.get("catalog") or []:
        for aspect in ("behaviour", "emits_event"):
            for project, status in (row.get(aspect) or {}).items():
                if status.get("state") in ("pending", "built") and status.get("awaits_commit"):
                    cells.append((f"規則 {row['code']} {aspect} / {project}", project, status["awaits_commit"]))
    return cells


def check_registry_awaits(ctx: Context) -> Result:
    """phase-sync1: a registry cell that still says "pending until <commit> is deployed" while A1 already runs that commit.

    "done" means running on A1, and nothing used to notice when that became true: on 2026-10-15 a rereading found 38
    cells that had been live since 10-04.  A cell that waits for a deployment names the commit (``awaits_commit``);
    this check asks A1 which commit each strategy's deploy clone is at and whether the awaited commit is part of it."""
    root = repos_root()
    # Reading an old origin/main here would answer "nothing to compare" about a registry that may already hold the cells this
    # check is for (review of #193): a registry that cannot be refreshed is an error (see _load_registry).
    registry = _load_registry(root)
    retired = retired_projects(registry)
    all_cells = awaiting_cells(registry)
    cells = [cell for cell in all_cells if cell[1] not in retired]
    skipped = sorted({cell[1] for cell in all_cells if cell[1] in retired})
    skipped_note = f"（已停用、不比對：{'、'.join(skipped)}）" if skipped else ""
    if not cells:
        return Result(WAITING, "登記冊沒有帶『等哪個提交』的未做格子，沒有東西要比對。" + skipped_note)
    heads: dict[str, str] = {}
    due, open_ = [], []
    for label, project, commit in cells:
        repo = root / REGISTRY_REPOS[project]
        if project not in heads:
            heads[project] = ctx.remote.git_head("a1", project)
            _refresh(repo)
        known = _git(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0
        if not known:
            raise RemoteError(f"{label}: 等的提交 {commit} 在 {repo} 找不到（寫錯或還沒推上遠端？）")
        deployed = _git(repo, "merge-base", "--is-ancestor", commit, heads[project])
        if deployed.returncode not in (0, 1):
            raise RemoteError(f"{label}: merge-base 出錯：{deployed.stderr.strip()[:120]}")
        (due if deployed.returncode == 0 else open_).append(f"{label}：等 {commit[:7]}，A1 現在 {heads[project][:7]}")
    if due:
        return Result(OBSERVED, f"登記冊有 {len(due)} 格還寫未做，但它們在等的提交已經在 A1 上跑了：該改已做（並重發登記冊）。" + skipped_note,
                      due + [f"（仍在等）{o}" for o in open_], needs_human=True, key=",".join(sorted(d.split("：")[0] for d in due)))
    return Result(WAITING, f"登記冊有 {len(open_)} 格在等部署，等的提交都還沒上 A1。" + skipped_note, open_)


# --- files the registry cites that changed on A1 since the registry's sources commit (phase-sync4) ------------------

#: The same shape trade-alerts' verify_registry_evidence.py recognises as a file citation.
_CITED_FILE = re.compile(r"(?<![\w./-])((?:(?:src|scripts|tools|tests|docs|deploy)/[\w./-]+\.\w+)|[\w-]+\.py)(?::\d+)?")


def cited_files(registry: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    """``{project: {path: [cell labels]}}`` for every file a ``done`` cell cites (a done claim is what drift can falsify)."""
    out: dict[str, dict[str, list[str]]] = {}

    def add(label: str, project: str, status: Mapping[str, Any]) -> None:
        if status.get("state") != "done":
            return
        for match in _CITED_FILE.finditer(str(status.get("evidence", ""))):
            labels = out.setdefault(project, {}).setdefault(match.group(1), [])
            if label not in labels:
                labels.append(label)

    for capability in registry.get("capabilities") or []:
        for project, status in (capability.get("status") or {}).items():
            add(f"能力 {capability['id']}", project, status)
    for row in registry.get("catalog") or []:
        for aspect in ("behaviour", "emits_event"):
            for project, status in (row.get(aspect) or {}).items():
                add(f"規則 {row['code']} {aspect}", project, status)
    return out


def _load_registry(root: Path) -> dict[str, Any]:
    ta = root / "trade-alerts"
    if _refresh(ta) is False:
        raise RemoteError(f"cannot refresh {ta} (git fetch failed): the registry on origin/main may be out of date")
    shown = _git(ta, "show", f"{os.environ.get('OBSERVATION_WATCH_REGISTRY_REF', 'origin/main')}:{REGISTRY_RELATIVE}")
    if shown.returncode != 0:
        raise RemoteError(f"cannot read the registry from {ta}: {shown.stderr.strip()[:120]}")
    registry = json.loads(shown.stdout)
    if isinstance(registry, Mapping):
        problems = lifecycle_problems(registry)
        if problems:       # fail closed: a stop declaration switches monitoring off, so a broken one is an error, never a quiet skip
            raise RemoteError("登記冊的 lifecycle 不能當停用聲明（監控不會因它略過任何策略）：" + "；".join(problems[:3]))
    return registry


def _blobs_at(repo: Path, commit: str, paths: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for start in range(0, len(paths), 80):
        chunk = paths[start:start + 80]
        done = _git(repo, "ls-tree", "-r", commit, "--", *chunk)
        if done.returncode != 0:
            raise RemoteError(f"git ls-tree {commit[:7]} in {repo}: {done.stderr.strip()[:120]}")
        found.update(_parse_ls_tree(done.stdout, f"git ls-tree {commit[:7]} in {repo.name}"))
    return found


def check_registry_drift(ctx: Context) -> Result:
    """phase-sync4: a file a ``done`` cell cites differs on A1 from the registry's ``sources`` commit.

    The cell's file:line evidence points at the ``sources`` commit; once the file on A1 is a different version, the line may
    have moved and the claim may no longer hold (10-04 and 10-15: cells stayed "done" or "pending" while the code under
    them changed).  This compares, for every cited file, the blob in the A1 deploy clone's HEAD with the blob at ``sources``;
    a difference means the cell needs re-verifying (and ``sources`` moving on, the f-27 way)."""
    root = repos_root()
    registry = _load_registry(root)
    drifted: list[tuple[str, str, str, str, list[str]]] = []
    checked = 0
    retired = retired_projects(registry)
    skipped = sorted(p for p in cited_files(registry) if p in retired)
    for project, files in sorted(cited_files(registry).items()):
        if project in retired:
            continue                           # stopped strategy: its code is not (or no longer) on A1, nothing to compare
        source = (registry.get("sources") or {}).get(project) or {}
        commit = source.get("commit")
        if not commit:
            raise RemoteError(f"{project}: the registry has no sources commit")
        repo = root / REGISTRY_REPOS[project]
        _refresh(repo)
        if _git(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
            raise RemoteError(f"{project}: sources commit {commit[:7]} not found in {repo}")
        paths = sorted(files)
        at_sources = _blobs_at(repo, commit, paths)
        asked = [p for p in paths if p in at_sources]
        on_a1 = ctx.remote.git_blobs("a1", project, asked)
        stray = sorted(set(on_a1) - set(asked))
        if stray:
            raise RemoteError(f"{project}: A1 answered about files that were not asked for: {stray[:3]!r}")
        for path in paths:
            if path not in at_sources:
                continue                       # the citation names no file in that repo (verify_registry_evidence reports those)
            checked += 1
            if on_a1.get(path) != at_sources[path]:
                a1_blob = on_a1.get(path)
                drifted.append((project, path, a1_blob[:7] if a1_blob else "（A1 上沒有這個檔案）", at_sources[path][:7], files[path]))
    skipped_note = f"（已停用、不比對：{'、'.join(skipped)}）" if skipped else ""
    if checked == 0 and any(p not in retired for p in cited_files(registry)):
        # every cited file is missing at the sources commit: that is a wrong sources commit or an unreadable tree, not "no drift"
        raise RemoteError("登記冊引用了檔案，但在 sources 提交上一個都找不到：sources 提交或引用寫法有問題，沒辦法比對")
    if not drifted:
        return Result(WAITING, f"登記冊引用的 {checked} 個檔案，在 A1 部署複本上都和 sources 提交是同一份。{skipped_note}")
    cells = {label for *_, labels in drifted for label in labels}
    evidence = [f"{project}／{path}：A1 {a1}，sources {src}；影響 {len(labels)} 格：" + "；".join(labels[:3]) + ("…" if len(labels) > 3 else "")
                for project, path, a1, src, labels in drifted]
    return Result(OBSERVED, f"登記冊引用的 {checked} 個檔案裡，{len(drifted)} 個在 A1 上和 sources 提交不一樣，影響 {len(cells)} 格："
                  "行號可能位移、說法可能不再成立，要重驗並把 sources 換到 A1 現行版。" + skipped_note,
                  evidence, needs_human=True, key=",".join(f"{p}:{path}:{a1}" for p, path, a1, _, _ in drifted))


# --- f-103: the yearly 50/50 rebalance between the competition strategy and 競賽策略・流星版 ---------------------------
# This check tells the operator when real money may be moved by hand, so it fails closed: anything it cannot read, type
# or order in time is not "flat", and a "you may transfer" it already sent is withdrawn on the first run that cannot judge.

#: The window opens on 1/1 UTC after both strategies' daily runs (00:10 UTC): 00:30 UTC = 08:30 Taipei.
YEARLY_OPEN = timedelta(minutes=30)
YEARLY_FIRST_YEAR = 2027
YEARLY_INPUT_FRESH_MINUTES = 90             # both reconcile fetches run every 15 minutes
YEARLY_CLOCK_SKEW = timedelta(minutes=5)    # how far "in the future" a host time may be; the run itself takes a while
YEARLY_DUST_USDT = 10.0                     # a coin worth less than this in the competition's spot wallet is not a position
YEARLY_DONE_GAP = 0.05                      # with this year's transfer recorded and both flat, this close is asked about as "done?"
#: the amount to move may drift this much inside one question; beyond it, it is a new one (the larger of the two)
YEARLY_SAME_MOVE_USDT = 10.0
YEARLY_SAME_MOVE_SHARE = 0.01
_METEOR_BOOK = ("entries", "stops", "pending", "retiring", "triggered", "unledgered", "entry_missing")
_COMPETITION_ASSETS = ("USDT", "BTC", "ETH", "BNB", "SOL", "PAXG")
_LEDGER_KINDS = ("transfer_in", "transfer_out", "earn_income", "dust_convert_out", "dust_convert_in")
#: only ``confirm`` of exactly such a result means "this year is done" (see ``check_yearly_rebalance``); ``ack`` never does
_YEARLY_CONFIRMABLE = re.compile(r"observed:(\d{4})-(verify|even|recorded)-")
#: once one of these has been DELIVERED, an earlier "you may transfer" is no longer outstanding
_YEARLY_WITHDRAWAL = re.compile(r"observed:\d{4}-(postponed|recorded)-|failed:revoked-")


@dataclass(frozen=True)
class _Side:
    equity: float            # USDT in the wallet that takes part
    why: list                # why it is not flat; empty = bear market and nothing held
    read_at: datetime        # when the exchange was read


def _amount(value: Any, what: str) -> float:
    """A finite, non-negative number; anything else (missing, text, bool, NaN) means the file cannot be judged.  The
    message names the field only: damaged content is never copied into a notice."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise RemoteError(f"{what} 不是非負有限數")
    return float(value)


def _need(data: Mapping[str, Any], key: str, kinds: Any, what: str) -> Any:
    if key not in data or not isinstance(data[key], kinds):
        raise RemoteError(f"{what} 缺 {key} 或型別不對")
    return data[key]


def _count(data: Mapping[str, Any], key: str, what: str) -> int:
    value = data.get(key)
    if type(value) is not int or value < 0:
        raise RemoteError(f"{what} 的 {key} 缺少或不是非負整數")
    return value


def _completed_day(value: Any, ctx: Context, who: str) -> date:
    """The last UTC day the daily run processed: at least the one that must be done by ``YEARLY_OPEN``, never a day that
    has not closed yet."""
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        day = None
    if day is None or not (ctx.now - YEARLY_OPEN).date() - timedelta(days=1) <= day <= ctx.now.date() - timedelta(days=1):
        raise RemoteError(f"{who}：每日執行的最後處理日不對（沒跟上、缺少或在未來）")
    return day


def _run_finished(value: Any, day: date, ctx: Context, who: str) -> datetime:
    """When the daily run that processed ``day`` wrote its result."""
    moment = parse_time(value)
    closed = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)
    if moment is None or not closed <= moment <= ctx.now + YEARLY_CLOCK_SKEW:
        raise RemoteError(f"{who}：每日執行完成時間缺少或不合理")
    return moment


def _live_snapshot(ctx: Context, path: str, who: str, after: datetime, started: str) -> tuple[dict[str, Any], datetime]:
    """A complete, fresh, real-money exchange reading whose every request was made after the daily run finished.
    ``started`` names the producer's time taken BEFORE its first request: 競賽策略 stamps ``fetched_at`` after its last
    request and ``reads_started_at`` before the first; 流星版 (the shared futures fetcher) stamps ``fetched_at`` before."""
    data = load_json(ctx.remote, "a1", path)
    if _need(data, "fetch_status", dict, who).get("complete") is not True:
        raise RemoteError(f"{who}：交易所讀取不完整")
    if data.get("execution_mode") != "LIVE":
        raise RemoteError(f"{who}：交易所讀取不是 LIVE")
    fetched = parse_time(data.get("fetched_at"))
    if fetched is None or not ctx.now - timedelta(minutes=YEARLY_INPUT_FRESH_MINUTES) <= fetched <= ctx.now + YEARLY_CLOCK_SKEW:
        raise RemoteError(f"{who}：交易所讀取過期、在未來或沒有時間")
    began = parse_time(data.get(started))
    if began is None or began > fetched:
        raise RemoteError(f"{who}：交易所讀取沒有可用的開始時間 {started}（產生快照的程式版本太舊，或內容不對）")
    if began <= after:
        raise RemoteError(f"{who}：交易所讀取開始得早於最近一次每日執行完成，還沒有執行後的讀數")
    return data, began


def _failures(state: Mapping[str, Any], name: str, who: str) -> int:
    """The producer's ``<name>_day`` / ``<name>(_day)s`` failure counter: 0 only when both are present and empty."""
    count_key, day_key = ("run_failures", "run_failure_day") if name == "run" else ("data_failure_days", "data_failure_day")
    count = _need(state, count_key, int, who)
    day = _need(state, day_key, (str, type(None)), who)
    if type(count) is not int or count < 0:
        raise RemoteError(f"{who}：{count_key} 不是非負整數")
    return count + (1 if day is not None else 0)


def _meteor_side(ctx: Context) -> _Side:
    who = "競賽策略・流星版"
    state = load_json(ctx.remote, "a1", V11_STATE)
    beat = load_json(ctx.remote, "a1", V11_HEARTBEAT)
    if state.get("execution_mode") != "LIVE":
        raise RemoteError(f"{who}：策略狀態檔不是 LIVE")
    day = _completed_day(state.get("last_close_day"), ctx, who)
    finished = _run_finished(beat.get("at"), day, ctx, who)          # the daily unit's own heartbeat; the guard saves the state too
    outcome = _need(beat, "outcome", str, f"{who} heartbeat")
    detail = _need(beat, "detail", dict, f"{who} heartbeat")
    # "ok" alone is not success: a run that could not get its data also writes "ok" (detail says so), and a run that
    # raised only counts itself in the state file
    opened = _need(state, "last_open_day", str, who)
    failures = _failures(state, "run", who) + _failures(state, "data_failure", who)
    succeeded = outcome == "ok" and "data_unavailable" not in detail
    if succeeded:
        _count(detail, "fills", f"{who} heartbeat")                   # what a finished run writes; anything else is damage
    completed = succeeded and not failures and opened == (day + timedelta(days=1)).isoformat()
    exchange, fetched = _live_snapshot(ctx, METEOR_EXCHANGE, who, finished, "fetched_at")
    balance = _need(exchange, "balance", dict, who)
    if balance.get("asset") != "USDT":
        raise RemoteError(f"{who}：合約錢包資產不是 USDT")
    equity = _amount(balance.get("wallet_balance"), f"{who} wallet_balance")
    positions = _need(exchange, "positions", list, who)
    orders = _need(exchange, "open_orders", list, who)
    core = _need(state, "core", dict, who)
    if core.get("row_mode") not in ("A", "B", "A'", "BEAR") or type(core.get("prior_bull")) is not bool:
        raise RemoteError(f"{who}：決策狀態讀不懂")
    book = _need(state, "book", dict, who)
    held = [k for k in _METEOR_BOOK if _need(book, k, dict, f"{who} 腿簿")]
    carried = _need(state, "stops_carry", dict, who)
    target = _need(state, "pending_target", (dict, type(None)), who)
    halt = _need(state, "safe_halt", (dict, type(None)), who)
    why = []
    if not completed:
        why.append("最近一次每日執行不是正常完成")
    if core["row_mode"] != "BEAR" or core["prior_bull"]:
        why.append("不是熊市")
    if positions or held or carried:
        why.append("還有持倉或腿簿未清")
    if orders or target is not None:
        why.append("還有掛單或未完成的調整")
    if halt is not None:
        why.append("安全暫停中")
    return _Side(equity, why, fetched)


def _competition_side(ctx: Context) -> _Side:
    """PAXG counts as a position; coins worth less than dust do not."""
    who = "競賽策略"
    state = load_json(ctx.remote, "a1", COMPETITION_STATE)
    beat = load_json(ctx.remote, "a1", COMPETITION_HEARTBEAT)
    if state.get("execution_mode") != "LIVE":
        raise RemoteError(f"{who}：策略狀態檔不是 LIVE")
    day = _completed_day(state.get("last_processed_utc_day"), ctx, who)
    # the state is saved by the daily run, a counted failure and the resume tool; the snapshot must be newer than both files
    finished = max(_run_finished(state.get("updated_at"), day, ctx, who), _run_finished(beat.get("at"), day, ctx, who))
    outcome = _need(beat, "outcome", str, f"{who} heartbeat")
    detail = _need(beat, "detail", dict, f"{who} heartbeat")
    if outcome == "ok":                                               # what a finished run writes; anything else is damage
        _need(detail, "decision_for", str, f"{who} heartbeat")
        _count(detail, "orders", f"{who} heartbeat")
    failures = _failures(state, "run", who)
    completed = outcome == "ok" and detail["decision_for"] == (day + timedelta(days=1)).isoformat() and not failures
    exchange, fetched = _live_snapshot(ctx, COMPETITION_EXCHANGE, who, finished, "reads_started_at")
    balances = _need(exchange, "balances", dict, who)
    orders = _need(exchange, "open_orders", list, who)
    if state.get("regime") not in ("bull", "bear"):
        raise RemoteError(f"{who}：牛熊判定讀不懂")
    target = _need(state, "pending_target_weights", dict, who)
    for weight in target.values():
        _amount(weight, f"{who} pending_target_weights")
    halt = _need(state, "safe_halt", (dict, type(None)), who)
    prices = _need(state, "prices_usdt", dict, who)
    quantities = {}
    for asset in sorted(set(balances) | set(_COMPETITION_ASSETS)):
        row = _need(balances, asset, dict, f"{who} 餘額")
        quantities[asset] = _amount(row.get("free"), f"{who} 可用餘額") + _amount(row.get("locked"), f"{who} 凍結餘額")
    held = []
    for asset, quantity in quantities.items():
        if asset == "USDT" or quantity == 0:
            continue
        price = _amount(prices.get(asset), f"{who} {asset} 價格")
        if price == 0:
            raise RemoteError(f"{who}：有 {asset} 餘額但價格是 0，無法判斷是不是零頭")
        if quantity * price >= YEARLY_DUST_USDT:
            held.append(asset)
    why = []
    if not completed:
        why.append("最近一次每日執行不是正常完成")
    if state["regime"] != "bear":
        why.append("不是熊市")
    if held:
        why.append("還持有 " + "、".join(held))
    if orders or target:
        why.append("還有掛單或未完成的調整")
    if halt is not None:
        why.append("安全暫停中")
    return _Side(quantities["USDT"], why, fetched)


def _ledger_transfers(ctx: Context) -> list[tuple[datetime, str, str, float]]:
    """``(effective_at, flow_id, kind, amount)`` of every real USDT transfer in the competition ledger, one per ``flow_id``.  Read
    strictly: a line that cannot be parsed, a money-movement row that cannot be understood, or one ``flow_id`` saying two
    different things is an error -- never "there was no transfer"."""
    seen: dict[str, tuple] = {}
    found = []
    for number, line in enumerate(ctx.remote.read("a1", audit("btc-competition", "trading_ledger.jsonl")).splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            raise RemoteError(f"競賽帳本第 {number} 行讀不懂")
        if row.get("event_type") != "capital_flow":
            continue
        what = f"競賽帳本第 {number} 行的資金紀錄"
        if row.get("kind") not in _LEDGER_KINDS:
            raise RemoteError(f"{what}種類不認得")
        if row["kind"] not in ("transfer_in", "transfer_out"):
            continue
        at = parse_time(row.get("effective_at"))
        asset, mode, flow_id = row.get("asset"), row.get("execution_mode"), row.get("flow_id")
        if (at is None or not isinstance(asset, str) or not asset or not isinstance(mode, str)
                or not isinstance(flow_id, str) or not flow_id.strip() or _amount(row.get("amount"), what) == 0):
            raise RemoteError(f"{what}欄位不齊")
        movement = (row["kind"], asset, float(row["amount"]), at, mode, is_test_event(row))
        if flow_id in seen:                                          # one movement, one row (the producer's rule)
            if seen[flow_id] != movement:
                raise RemoteError(f"{what}和同一個 flow_id 的另一筆內容不一致")
            continue
        seen[flow_id] = movement
        if asset == "USDT" and mode == "LIVE" and not is_test_event(row):
            found.append((at, flow_id, row["kind"], float(row["amount"])))
    return found


def _episode(extra: dict[str, Any], kind: str, subject: str, ctx: Context, move: float = 0.0,
             total: float = 0.0) -> tuple[str, str, int]:
    """``(identity, started, weeks since)`` of the current question.  It stays the same question only while the kind, its
    ``subject`` (the ledger rows and the direction) and, within tolerance, the amount stay the same on consecutive
    judgements.  Anything else -- including a run that could not judge -- starts a new one with a number that is never
    used again, so an ack, a delivered notice or a confirmation of an earlier question can never apply to a later one."""
    now = extra.get("episode")
    same = (isinstance(now, dict) and now.get("kind") == kind and now.get("subject") == subject
            and abs(move - now["move"]) <= max(YEARLY_SAME_MOVE_USDT, YEARLY_SAME_MOVE_SHARE * total))
    if not same:
        extra["seq"] = int(extra.get("seq", 0)) + 1
        now = {"kind": kind, "subject": subject, "move": move, "n": extra["seq"], "since": ctx.now.isoformat(timespec="seconds")}
        extra["episode"] = now
    since = parse_time(now["since"])
    return f"{since:%m%d%H%M%S}n{now['n']}", now["since"], max(0, (ctx.now - since).days // 7)


def _yearly_judgement(ctx: Context) -> Result:
    meteor, competition = _meteor_side(ctx), _competition_side(ctx)
    every_transfer = _ledger_transfers(ctx)                          # read before the window too: a bad ledger is found early
    year = ctx.now.year
    facts = [f"競賽策略（現貨 USDT）{competition.equity:,.2f}；競賽策略・流星版（合約錢包 USDT）{meteor.equity:,.2f}"]
    opens = datetime(max(year, YEARLY_FIRST_YEAR), 1, 1, tzinfo=timezone.utc) + YEARLY_OPEN
    extra = dict(ctx.previous or {})
    carried = {name: extra[name] for name in ("go_ahead", "seq") if extra.get(name)}
    if ctx.now < opens:
        return Result(WAITING, f"年度各半調回：下一次從 {opens.astimezone(TAIPEI):%Y/%m/%d %H:%M}（台北）起提醒。", facts, extra=carried)
    if extra.get("year") != year:
        extra = {"year": year, **carried}
    extra.pop("revoked", None)
    confirmed = _YEARLY_CONFIRMABLE.match(ctx.confirmed)
    if extra.get("done") or (confirmed and int(confirmed.group(1)) == year):
        return Result(WAITING, f"{year} 年度各半調回已確認完成，下一次是 {year + 1}/01/01。", facts, extra={"year": year, "done": True})
    total = competition.equity + meteor.equity
    if total <= 0:
        raise RemoteError("兩邊 USDT 合計是 0，無法判斷")
    # a transfer counts only if it took effect inside this year's window and before both exchange readings
    until = min(competition.read_at, meteor.read_at)
    recorded = [t for t in every_transfer if opens <= t[0] <= until and t[0].year == year]
    seen = f"帳本有今年的 USDT 劃轉 {len(recorded)} 筆（最近 {taipei(max(t[0] for t in recorded))} 台北）" if recorded else ""
    # part of the key of a question about those rows: a confirmation never covers a row that appeared or changed afterwards
    content = sorted([flow_id, kind, amount, at.isoformat()] for at, flow_id, kind, amount in recorded)
    rows = hashlib.sha256(json.dumps(content).encode()).hexdigest()[:8]
    why = [f"競賽策略：{'、'.join(competition.why)}"] if competition.why else []
    why += [f"競賽策略・流星版：{'、'.join(meteor.why)}"] if meteor.why else []
    if why:
        identity, _, _ = _episode(extra, "recorded" if recorded else "postponed", rows if recorded else "", ctx)
        if recorded:
            return Result(OBSERVED, f"{year} 年度各半調回：現在先不要轉帳（不是兩邊熊市而且空手）。帳本已有今年的劃轉紀錄，金額現在無法比對。",
                          [*why, seen + "：你確認那就是年度調回，我才停止今年的提醒", *facts], needs_human=True,
                          key=f"{year}-recorded-{identity}-{rows}", extra=extra, tail="在對話裡告訴我那筆是不是年度調回。")
        return Result(OBSERVED, f"{year} 年度各半調回到期，但現在先不要轉帳：要兩支都在熊市而且空手。符合時會再通知你。",
                      [*why, *facts], needs_human=True, key=f"{year}-postponed-{identity}", extra=extra, tail="現在不用做任何事。")
    gap = abs(competition.equity - meteor.equity) / total
    move = abs(competition.equity - meteor.equity) / 2
    source, target = ("競賽策略的現貨", "U 本位合約") if competition.equity > meteor.equity else ("U 本位合約", "競賽策略的現貨")
    order = f"在幣安把約 {move:,.2f} USDT 從{source}劃轉到{target}（不是資金帳戶）"
    read = f"讀數時間（台北）競賽 {taipei(competition.read_at)}、流星版 {taipei(meteor.read_at)}"
    check = "轉之前先在幣安 App 確認兩邊仍空手、沒有掛單、可劃轉餘額足夠；台北 08:00～08:30 每日執行時段不要轉。"
    kind = "even" if round(move, 2) == 0 else "verify" if recorded and gap <= YEARLY_DONE_GAP else "ready"
    identity, started, week = _episode(extra, kind, rows if kind == "even" else f"{rows} {source}", ctx, move, total)
    extra["go_ahead"] = identity                                      # outstanding until a withdrawal is DELIVERED
    if kind == "even":
        return Result(OBSERVED, f"{year} 年度各半調回：兩邊金額已經相等，不用劃轉（{read}）。",
                      [facts[0], "不用在幣安做任何轉帳，也不用記帳", "在對話裡告訴我確認，今年就不再提醒"],
                      needs_human=True, key=f"{year}-even-{identity}-w{week}", extra=extra, tail="這個檢查每年都會提醒，不會結案。")
    if kind == "verify":
        return Result(OBSERVED, f"{year} 年度各半調回：看起來已經做了，等你確認。先不要再轉（兩邊差合計的 {gap:.1%}；{read}）。",
                      [facts[0], seen + "：如果那就是年度調回，告訴我確認，今年才停止提醒",
                       f"只有那筆是別的用途時才需要再轉：{order}。{check}", "轉帳要記到 Google 表的「資金劃轉紀錄表」分頁"],
                      needs_human=True, key=f"{year}-verify-{identity}-{rows}-w{week}", extra=extra, tail="這個檢查每年都會提醒，不會結案。")
    third = "轉完記到 Google 表的「資金劃轉紀錄表」分頁"
    if recorded:
        third = f"帳本已有今年的劃轉紀錄，但兩邊仍差合計的 {gap:.1%}；{third}"
    return Result(OBSERVED, f"{year} 年度各半調回：兩支現在都在熊市而且空手，可以轉帳（兩邊差合計的 {gap:.1%}；{read}）。{check}",
                  [facts[0], order, third, "再把金額與時間告訴我，競賽策略帳本由我登記（流星版不用登記）"],
                  needs_human=True, key=f"{year}-ready-{identity}-w{week}", extra=extra, tail="這個檢查每年都會提醒，不會結案。")


def check_yearly_rebalance(ctx: Context) -> Result:
    """f-103: once a year (from 1/1 08:30 Taipei, first 2027) the competition strategy and 競賽策略・流星版 go back to half each.
    The operator moves the money by hand, and only while both are flat in a bear market; this check tells them when.

    * not flat -> "do not transfer yet"; both flat -> amount and direction, repeated weekly ("equal" -> nothing to move);
    * both flat, a transfer of this year recorded and the sides within ``YEARLY_DONE_GAP`` -> "looks done, confirm?";
    * the year stops only on ``confirm yearly-rebalance --key <that result>`` after the operator says so.  The ledger cannot
      say why a transfer was made, so it never closes the year by itself, and a plain ``ack`` only silences a repeat;
    * inputs are read and validated all year.  While a "you may transfer" is outstanding -- from the moment it is produced
      until a message taking it back has actually been delivered -- a run that cannot judge withdraws it at once
      (``failed``) instead of waiting for the usual three errors.

    Never ``closable``: it comes back every year."""
    previous = dict(ctx.previous or {})
    if _YEARLY_WITHDRAWAL.match(ctx.notified):
        previous.pop("go_ahead", None)
    try:
        return _yearly_judgement(replace(ctx, previous=previous))
    except Exception as exc:  # noqa: BLE001 -- anything that stops the judgement must withdraw an outstanding go-ahead
        withdrawn = previous.get("go_ahead") or previous.get("revoked")
        # a question that could be answered ("may transfer", "was that it?") does not survive a run that cannot judge:
        # whatever comes back afterwards is a new one.  "not yet" asks nothing, so a passing error does not repeat it.
        if (previous.get("episode") or {}).get("kind") != "postponed":
            previous.pop("episode", None)
        if not withdrawn:
            exc.carry = previous                                      # run_checks stores this with the error
            raise
        previous["revoked"] = withdrawn
        reason = str(exc)[:120] if isinstance(exc, RemoteError) else type(exc).__name__
        return Result(FAILED, "年度各半調回：先不要劃轉。上一則轉帳通知作廢，現在無法確認兩邊是否空手。",
                      [reason, "如果已經轉了，把金額與時間告訴我", "能確認之後會再通知你"],
                      key=f"revoked-{withdrawn}", extra=previous, tail="在確認之前不要依照舊通知操作。")


CHECKS: tuple[Check, ...] = (
    Check("sheet-tab-names", "三支策略的新交易走新分頁名", ("f-26",), check_sheet_tab_names),
    Check("competition-fill", "競賽策略現貨成交送上表", ("e-2",), check_competition_fill),
    Check("dev-crypto-x5b", "開發機加密策略依訊號進場、移動停損、停損觸發（x5b）", ("phase-x5b",), check_dev_crypto_x5b),
    Check("dev-v11-cycle", "開發機 V11（競賽策略・流星版）在測試網完整跑一個日循環", ("phase-v10-p3",), check_dev_v11_cycle),
    Check("health-publish", "維運讀數發布單元兩台連續正常", ("f-45",), check_health_publish),
    Check("dust-convert", "競賽策略第一次真實粉塵轉換", ("f-66",), check_dust_convert),
    Check("yearly-rebalance", "競賽策略與競賽策略・流星版每年各半調回的提醒", ("f-103",), check_yearly_rebalance),
    Check("competition-paxg", "A1 競賽策略第一批 PAXG 成交：帳本、Google 表對帳，請人工看表與幣安 App", ("phase-r033-p4",), check_competition_paxg),
    Check("a1-stable", "A1 三支策略與主機讀數連續正常（x8、f-63、x5 的穩定天數）", ("phase-x8", "f-63", "phase-x5"), check_a1_stable),
    Check("crypto-one-entry-a-day", "A1 加密策略同一個 UTC 日只進場一次", ("f-63",), check_crypto_one_entry_a_day),
    Check("crypto-stop", "A1 加密策略停損觸發與移動停損", ("phase-x5",), check_crypto_stop),
    Check("momentum-halt-notice", "A1 動能策略真實安全暫停通知在預期時間內送出", ("f-38",), check_momentum_halt_notice),
    Check("status-alerts", "A1 第一則真實狀態告警", ("f-23", "f-40", "f-41"), check_status_alerts),
    Check("reminders", "A1 持續提醒", ("f-39",), check_reminders),
    Check("pending-expired", "對帳標記逾時通知", ("f-30",), check_pending_expired),
    Check("repair-recurring", "自動補寫重複發生通知", ("phase-g2",), check_repair_recurring),
    Check("safe-halt-notice", "A1 第一則真實 R3 策略通知", ("f-35", "f-37"), check_safe_halt_notice),
    Check("registry-awaits", "登記冊等部署的格子：等的提交已上 A1", ("phase-sync1",), check_registry_awaits),
    Check("registry-drift", "登記冊引用的檔案在 A1 上已和 sources 提交不同", ("phase-sync4",), check_registry_drift),
)


# --- state, notification ----------------------------------------------------------------------------------------

def run_checks(remote: Remote, now: datetime, previous: Mapping[str, Any], checks: Iterable[Check] = CHECKS,
               only: str | None = None) -> dict[str, dict[str, Any]]:
    checks = tuple(checks)
    known_ids = {check.id for check in checks}
    # drop a stored entry for a check that no longer exists (e.g. removed from CHECKS): otherwise it is carried
    # forward forever, since nothing below ever touches an id that is not in ``checks``.
    items = {id_: entry for id_, entry in (previous.get("items") or {}).items() if id_ in known_ids}
    for check in checks:
        if only and check.id != only:
            continue
        old = dict(items.get(check.id) or {})
        try:
            result = check.run(Context(remote, now, old.get("extra") or {}, str(old.get("notified_key") or ""),
                                       str(old.get("confirmed_key") or "")))
            errors = 0
        except Exception as exc:  # noqa: BLE001 -- a broken check must show up as an error, never stop the others
            errors = int(old.get("consecutive_errors", 0)) + 1
            # ``carry``: what the check wants remembered although it failed; otherwise nothing changes
            result = Result(ERROR, f"檢查本身出錯（連續 {errors} 次）：{type(exc).__name__}: {str(exc)[:140]}",
                            extra=getattr(exc, "carry", old.get("extra") or {}))
        entry = {"id": check.id, "title": check.title, "covers": list(check.covers), "state": result.state,
                 "summary": result.summary, "evidence": result.evidence, "needs_human": result.needs_human,
                 "closable": result.closable, "key": result.key, "checked_at": now.isoformat(timespec="seconds"),
                 "consecutive_errors": errors, "extra": result.extra, "tail": result.tail,
                 "since": old.get("since") if old.get("state") == result.state and old.get("since") else now.isoformat(timespec="seconds"),
                 "notified_key": old.get("notified_key"), "acked_key": old.get("acked_key"),
                 "confirmed_key": old.get("confirmed_key"),
                 "send_failures": old.get("send_failures")}
        if result.state == WAITING:
            entry["notified_key"] = None        # the next time it is observed, tell again
        items[check.id] = entry
    return items


def notice_for(entry: Mapping[str, Any]) -> str | None:
    """The one message for this entry, or None when there is nothing new to say."""
    state, key = entry["state"], f"{entry['state']}:{entry.get('key', '')}"
    if state == ERROR and entry.get("consecutive_errors", 0) < ERRORS_BEFORE_NOTICE:
        return None
    if state not in (OBSERVED, FAILED, ERROR) or entry.get("notified_key") == key:
        return None
    # An ack is kept while the check goes back to waiting (``notified_key`` is not): when the very same result comes
    # back, it was already dealt with -- telling again would send a message nobody can act on (f-71).
    if state == OBSERVED and entry.get("acked_key") == key:
        return None
    covers = "、".join(entry["covers"])
    if state == OBSERVED:
        head = f"【觀察區】{covers}：" + ("條件已到，機器查證全部通過，可以結案" if entry.get("closable") and not entry.get("needs_human")
                                          else "條件已到，需要你確認")
        tail = ("我在對話中讀到就當場查證、結案並標記處理完；標記之前，報告會一直顯示這一項。"
                if entry.get("closable") and not entry.get("needs_human")
                else "確認後在對話裡告訴我，我再結案。")
    elif state == FAILED:
        head, tail = f"【觀察區失敗】{covers}：不符合預期", "我在對話中讀到就當場重開這一項、加進等待決定並查原因。"
    else:
        head, tail = f"【觀察區】{covers}：自動檢查壞了", "我在對話中讀到就當場修。"
    lines = [head, entry["summary"], *(f"・{e}" for e in entry.get("evidence", [])[:4]), entry.get("tail") or tail]
    return "\n".join(lines)


def send_line(text: str, env: Mapping[str, str] = os.environ) -> bool:
    """Push one text message to the operator on LINE (standard library only).  False on any failure, a missing variable
    included; the token never reaches a log or an exception text."""
    token, to = env.get("LINE_CHANNEL_ACCESS_TOKEN"), env.get("LINE_RECIPIENT_ID")
    if not token or not to:
        return False
    body = json.dumps({"to": to, "messages": [{"type": "text", "text": text[:LINE_TEXT_LIMIT]}]}).encode("utf-8")
    request = urllib.request.Request("https://api.line.me/v2/bot/message/push", data=body,
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            return 200 <= reply.status < 300
    except Exception:  # noqa: BLE001 -- a quota refusal (429), a bad token or no network: retried next run
        return False


def send_telegram(text: str, env: Mapping[str, str] = os.environ) -> bool:
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data), timeout=20) as reply:
            return json.load(reply).get("ok") is True
    except Exception:  # noqa: BLE001 -- the token must never reach a log; a failed send is retried next run
        return False


def _delivered(send: Callable[[str], bool], text: str) -> bool:
    """One send attempt; a sender that raises counts as a failed attempt and never stops the round (the other messages)."""
    try:
        return send(text) is True
    except Exception:  # noqa: BLE001 -- the text may carry nothing secret, the exception might: report nothing
        return False


def _failed_runs(stored: Any, key: str) -> int:
    """How many runs in a row failed to deliver THIS message, from the stored counter.  Anything but a well-formed counter
    for the same message (a damaged file, another message, a wrong type) counts as no failures yet."""
    if not isinstance(stored, dict) or stored.get("key") != key:
        return 0
    n = stored.get("n")
    return n if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 1000 else 0


def notify(items: dict[str, dict[str, Any]], send: Callable[[str], bool],
           fallback: Callable[[str], bool] | None = None) -> list[str]:
    """Send each entry's one message through ``send`` (LINE).  When ``send`` has failed for
    ``LINE_FAILED_RUNS_BEFORE_TELEGRAM`` runs in a row for the SAME message, send it once through ``fallback``
    (Telegram) with a first line saying why.  A message nobody received is not marked as sent: the next run tries again."""
    sent = []
    for entry in items.values():
        text = notice_for(entry)
        if not text:
            entry["send_failures"] = None
            continue
        key = f"{entry['state']}:{entry.get('key', '')}"
        delivered = _delivered(send, text)
        if delivered:
            entry["send_failures"] = None
        else:
            failed = _failed_runs(entry.get("send_failures"), key) + 1
            entry["send_failures"] = {"key": key, "n": failed}
            if fallback is not None and failed >= LINE_FAILED_RUNS_BEFORE_TELEGRAM:
                delivered = _delivered(fallback, "（LINE 送不出去，改用 Telegram 發這一則）\n" + text)
                if delivered:
                    entry["send_failures"] = None
        if delivered:
            entry["notified_key"] = key
            sent.append(entry["id"])
    return sent


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def report(state: Mapping[str, Any]) -> str:
    rows = [f"檢查時間：{taipei_text(state.get('checked_at')) if state.get('checked_at') else '（還沒跑過）'}"]
    for entry in (state.get("items") or {}).values():
        if entry["state"] == OBSERVED and entry.get("acked_key") == f"{entry['state']}:{entry.get('key', '')}":
            rows.append(f"✓ 已處理 {'／'.join(entry['covers'])}（{entry['title']}）")
            continue
        flag = {"observed": "✔ 已觀察到", "waiting": "… 等待中", "failed": "✘ 失敗", "error": "! 檢查壞了"}[entry["state"]]
        extra = "（可結案）" if entry.get("closable") and not entry.get("needs_human") and entry["state"] == OBSERVED else \
                "（需要你確認）" if entry.get("needs_human") and entry["state"] == OBSERVED else ""
        rows.append(f"{flag}{extra} {'／'.join(entry['covers'])}：{entry['summary']}")
        rows += [f"    {e}" for e in entry.get("evidence", [])[:4]] if entry["state"] != WAITING else []
    return "\n".join(rows)


def main(argv: list[str] | None = None, remote: Remote | None = None, send: Callable[[str], bool] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("run", "report", "ack", "confirm"), nargs="?", default="run")
    parser.add_argument("check_id", nargs="?", help="ack / confirm: the check whose current result has been dealt with")
    parser.add_argument("--key", help="confirm: the exact state:key (report --json) the operator confirmed")
    parser.add_argument("--state", type=Path, default=Path(os.environ.get("OBSERVATION_WATCH_STATE", DEFAULT_STATE)))
    parser.add_argument("--dry-run", action="store_true", help="check, print, but do not send or save")
    parser.add_argument("--only", help="run only this check id")
    parser.add_argument("--json", action="store_true", help="report: print the state as JSON")
    args = parser.parse_args(argv)
    if args.command == "report":
        previous = load_state(args.state)
        print(json.dumps(previous, ensure_ascii=False, indent=2) if args.json else report(previous))
        return 0
    args.state.parent.mkdir(parents=True, exist_ok=True)
    # The state is read only after the lock is held: a run that waited behind another one must decide from what
    # that run saved, not from what it read earlier (otherwise a message already sent could be sent again).
    with open(args.state.with_suffix(".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if args.command in ("ack", "confirm") else fcntl.LOCK_NB))
        except OSError:
            print("另一個偵測正在跑，這一輪略過。")
            return 0
        previous = load_state(args.state)
        if args.command == "confirm":
            # bound to one result: if a newer one has replaced what the operator saw, nothing is confirmed
            entry = (previous.get("items") or {}).get(args.check_id or "")
            current = f"{entry['state']}:{entry.get('key', '')}" if entry else ""
            if args.check_id != "yearly-rebalance" or not _YEARLY_CONFIRMABLE.match(current) or args.key != current:
                print(f"沒有確認任何事：要確認的是 {args.key}，目前的結果是 {current or '（沒有這個檢查）'}；"
                      "只有 yearly-rebalance 的 verify／even／recorded 結果可以確認。", file=sys.stderr)
                return 3
            entry["confirmed_key"] = entry["acked_key"] = current
            save_state(args.state, previous)
            print(f"已確認：{args.check_id}（{current}）")
            return 0
        if args.command == "ack":
            entry = (previous.get("items") or {}).get(args.check_id or "")
            if not entry:
                print(f"沒有這個檢查：{args.check_id}", file=sys.stderr)
                return 2
            entry["acked_key"] = f"{entry['state']}:{entry.get('key', '')}"
            save_state(args.state, previous)
            print(f"已標記處理完：{args.check_id}（{entry['acked_key']}）")
            return 0
        now = datetime.now(timezone.utc)
        state = {"checked_at": now.isoformat(timespec="seconds"),
                 "items": run_checks(remote or Remote(), now, previous, only=args.only)}
        if args.only:   # keep the other checks' stored results
            state["items"] = {**(previous.get("items") or {}), **state["items"]}
        if not args.dry_run:
            notify(state["items"], send or send_line, None if send else send_telegram)
            try:
                save_state(args.state, state)
            except OSError as exc:
                # Known limit: a message already sent is not remembered, so the next run may send it again.
                print(f"狀態檔存不進去（{exc}）：已發出的通知沒有記下來，下一輪可能重複發送。", file=sys.stderr)
                return 1
        print(report(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
