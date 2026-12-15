"""The shared verified-close repair runner (fleet-error-catalog/v2).

Every test drives ``run_repair_round`` end to end against files in a temp
directory, with a fake adapter in place of the exchange: what is asserted is
what lands in the ledger, the fleet event log, the request queue and
``ops_export.json`` -- the four things a strategy host actually keeps.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from trade_alerts import (
    RUNNER_CODES,
    PositionStillOpen,
    RepairAdapter,
    RepairPaths,
    build_evidence,
    catalog_entry,
    find_open_event,
    load_error_catalog,
    outstanding_error_requests,
    pause_env_name,
    read_fleet_events,
    read_ledger,
    record_request_outcome,
    repair_paused,
    run_repair_round,
)
from trade_alerts import repair_runner, unrecorded_fill
from trade_alerts.fleet_event_log import FleetEventLogError

OPENED_MS = 1788408032535


def _open(trade_id="T1", symbol="PUFFER_USDT", side="long"):
    return {
        "event_id": f"open-{trade_id}", "event_type": "trade_open", "trade_id": trade_id, "symbol": symbol,
        "side": side, "volume": 27376.0, "price": 0.0183, "fee": 0.2504904, "contract_size": 1.0, "leverage": 3,
        "event_epoch_ms": OPENED_MS,
    }


def _fill(*, realized_pnl="-23.81712", side="sell", time_ms=OPENED_MS + 2_400_000):
    return {"trade_id": "900", "order_id": "222798734", "price": "0.01743", "quantity": "27376",
            "commission": "0.23858184", "realized_pnl": realized_pnl, "time_ms": time_ms, "side": side}


class _Ledger:
    """A strategy's own ledger writer: one JSON line per append."""

    def __init__(self, path):
        self.path = Path(path)

    def append(self, event_type, **fields):
        event_id = f"{event_type}-{fields.get('trade_id')}"
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event_id": event_id, "event_type": event_type, "writer": "strategy",
                                     **fields}) + "\n")
        return event_id


class _Exchange:
    """Fake adapter. ``script[trade_id]`` is a list consumed one item per
    fetch: a list of fills, ``"open"`` (still holding the position), or an
    exception instance to raise. The last item repeats."""

    def __init__(self, ledger_path, script):
        self.ledger_path = ledger_path
        self.script = script
        self.fetches: list[str] = []
        self.projections: list[str] = []
        self.projection_error: Exception | None = None
        self.staging_error: Exception | None = None

    def fetch(self, trade_id):
        self.fetches.append(trade_id)
        steps = self.script[trade_id]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if step == "open":
            raise PositionStillOpen(f"{trade_id} still open")
        if isinstance(step, Exception):
            raise step
        return build_evidence(
            open_event=find_open_event(read_ledger(self.ledger_path), trade_id), sell_fills=step,
            trailing_order_id=None, artifact_name="binance_user_trades:PUFFERUSDT",
            method="read_only_binance_user_trades",
        )

    def staging(self, path):
        if self.staging_error is not None:
            raise self.staging_error
        return _Ledger(path).append

    def project(self, trade_id):
        if self.projection_error is not None:
            raise self.projection_error
        self.projections.append(trade_id)
        return f"intent-{trade_id}"

    def adapter(self, project="trend-meteor"):
        return RepairAdapter(project=project, fetch_evidence=self.fetch, staging_ledger=self.staging,
                             queue_projection=self.project)


@pytest.fixture
def host(tmp_path):
    audit = tmp_path / "audit"
    audit.mkdir()
    paths = RepairPaths(
        ledger=str(audit / "trading_ledger.jsonl"), ledger_status=str(audit / "ledger_status.json"),
        fleet_event_log=str(audit / "fleet_event_log.jsonl"), request_queue=str(audit / "error_requests.jsonl"),
        evidence_dir=str(audit / "verified-close-evidence"), ops_export=str(audit / "ops_export.json"),
    )
    return paths


def _seed(paths, *opens):
    with open(paths.ledger, "a", encoding="utf-8") as handle:
        for event in opens:
            handle.write(json.dumps(event) + "\n")
    Path(paths.ledger_status).write_text(json.dumps({
        "value": "DIVERGED",
        "evidence": {"position_diffs": [{"symbol": event["symbol"]} for event in opens]},
    }), encoding="utf-8")


def _events(paths, code=None):
    return [event for event in read_fleet_events(paths.fleet_event_log) if code is None or event["code"] == code]


def _export(paths):
    return json.loads(Path(paths.ops_export).read_text(encoding="utf-8"))


def _round(exchange, paths, **kwargs):
    kwargs.setdefault("paused", False)
    return run_repair_round(exchange.adapter(kwargs.pop("project", "trend-meteor")), paths, **kwargs)


FAILED, REPAIRED, BLOCKED = "VERIFIED_CLOSE_REPAIR_FAILED", "VERIFIED_CLOSE_AUTO_REPAIRED", "VERIFIED_CLOSE_REPAIR_BLOCKED"
WRONG_SIDE = [_fill(side="buy")]  # a long closed by a BUY: structurally not this trade's close


# --------------------------------------------------------------------------- #
# R1: repaired, silently
# --------------------------------------------------------------------------- #
def test_a_clean_orphan_is_written_through_the_strategys_writer_and_nobody_is_told(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})

    result = _round(exchange, host)

    assert [item["trade_id"] for item in result["repaired"]] == ["T1"]
    rows = read_ledger(host.ledger)
    assert [row["event_type"] for row in rows] == [
        "trade_open", "reconciliation_evidence_recorded", "fill", "trade_close", "position_reconciled_closed",
    ]
    assert all(row["writer"] == "strategy" for row in rows[1:])
    assert exchange.projections == ["T1"]
    [event] = _events(host)
    assert (event["code"], event["risk_tier"]) == (REPAIRED, "R1")
    assert event["details"]["pnl_source"] == "local"
    assert event["measurements"]["net_pnl"] == rows[3]["net_pnl"]
    assert list(Path(host.evidence_dir).glob("T1-*.json"))
    assert outstanding_error_requests(host.request_queue) == []   # R1 never opens a request
    assert _export(host)["notices"] == []


def test_a_pnl_disagreement_is_written_with_the_exchanges_figure(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill(realized_pnl="-20.0")]]})

    _round(exchange, host)

    close = read_ledger(host.ledger)[3]
    assert close["gross_pnl"] == -20.0
    assert close["reconciliation"]["pnl_source"] == "exchange_realized"
    [event] = _events(host)
    assert event["details"]["pnl_source"] == "exchange_realized"
    assert event["details"]["local_gross_pnl"] == close["reconciliation"]["local_gross_pnl"]
    assert _export(host)["notices"] == []


def test_a_short_position_is_repaired_with_a_buy_close(host):
    _seed(host, _open(side="short"))
    exchange = _Exchange(host.ledger, {"T1": [[_fill(side="buy", realized_pnl="23.81712")]]})

    assert [item["trade_id"] for item in _round(exchange, host)["repaired"]] == ["T1"]


def test_a_failed_projection_does_not_undo_the_repair(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    exchange.projection_error = RuntimeError("outbox locked")

    result = _round(exchange, host)

    assert result["repaired"][0]["projection"] == {"error": "RuntimeError: outbox locked"}
    assert _events(host)[0]["details"]["projection"]["error"] == "RuntimeError: outbox locked"
    assert _export(host)["notices"] == []


# --------------------------------------------------------------------------- #
# ordering: one write per round, several orphans in turn
# --------------------------------------------------------------------------- #
def test_several_orphans_are_repaired_one_per_round_in_order(host):
    _seed(host, _open("T1", "AAA_USDT"), _open("T2", "BBB_USDT"))
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]], "T2": [[_fill()]]})

    first = _round(exchange, host)
    assert [item["trade_id"] for item in first["repaired"]] == ["T1"]
    assert first["deferred"] == ["T2"]
    assert exchange.fetches == ["T1"]          # the deferred one is not even queried

    second = _round(exchange, host)
    assert [item["trade_id"] for item in second["repaired"]] == ["T2"]
    assert second["candidates"] == ["T2"]


def test_a_failing_orphan_does_not_hold_up_the_next_one(host):
    _seed(host, _open("T1", "AAA_USDT"), _open("T2", "BBB_USDT"))
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE], "T2": [[_fill()]]})

    result = _round(exchange, host)

    assert [item["trade_id"] for item in result["failed"]] == ["T1"]
    assert [item["trade_id"] for item in result["repaired"]] == ["T2"]


def test_a_position_still_open_is_not_a_failure(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": ["open"]})

    for _ in range(5):
        result = _round(exchange, host)

    assert result["still_open"] == [{"trade_id": "T1", "reason": "T1 still open"}]
    assert _events(host) == []
    assert outstanding_error_requests(host.request_queue) == []


# --------------------------------------------------------------------------- #
# R2: retry, escalate once on the Nth consecutive failure
# --------------------------------------------------------------------------- #
def test_structural_failures_escalate_on_the_third_and_notify_exactly_once(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE]})

    for expected_attempt in (1, 2):
        result = _round(exchange, host)
        assert result["failed"][0]["attempt"] == expected_attempt
        assert _export(host)["notices"] == []
    third = _round(exchange, host)

    assert third["escalated"][0]["attempt"] == 3
    events = _events(host, FAILED)
    assert [event["details"]["escalated"] for event in events] == [False, False, True]
    assert {event["risk_tier"] for event in events} == {"R2"}
    [request] = outstanding_error_requests(host.request_queue)
    assert (request["code"], request["risk_tier"]) == (FAILED, "R2")
    assert events[-1]["details"]["request_id"] == request["request_id"]
    [notice] = _export(host)["notices"]
    assert notice["code"] == "MET.VERIFIED_CLOSE_REPAIR_FAILED" and notice["critical"] is False
    assert "給 AI 的追查指令" in notice["text"]
    assert "not this trade's close" in notice["text"]

    # rounds 4 and 5 keep trying, silently
    for _ in range(2):
        later = _round(exchange, host)
        assert later["failed"][0]["silent"] is True
    assert len(_events(host, FAILED)) == 3
    assert len(_export(host)["notices"]) == 1
    assert len(outstanding_error_requests(host.request_queue)) == 1


def test_an_exchange_that_cannot_be_queried_counts_as_a_failure(host):
    """Decision B (2026-09-22): otherwise a broken API key would never reach
    anyone."""
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [ConnectionError("api.binance.com timed out")]})

    for _ in range(3):
        result = _round(exchange, host)

    assert result["escalated"][0]["reasons"] == ["evidence fetch failed: ConnectionError: api.binance.com timed out"]
    assert len(_export(host)["notices"]) == 1


def test_a_failed_evidence_fetch_keeps_no_signature_in_requests_events_or_export(host, caplog):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [requests.ConnectionError("url: /fapi/v1/userTrades?signature=deadbeefcafe")]})

    for _ in range(3):
        result = _round(exchange, host)

    assert result["escalated"][0]["reasons"] == ["evidence fetch failed: ConnectionError: request failed"]
    written = "".join(p.read_text(encoding="utf-8") for p in Path(host.ledger).parent.rglob("*") if p.is_file())
    assert "deadbeef" not in written + caplog.text + repr(result)


def test_a_still_open_round_neither_counts_nor_resets(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE, "open", WRONG_SIDE, WRONG_SIDE]})

    outcomes = [_round(exchange, host) for _ in range(4)]

    assert outcomes[1]["still_open"] and not outcomes[1]["failed"]
    assert outcomes[3]["escalated"][0]["attempt"] == 3


def test_a_later_success_after_escalating_closes_the_request_automatically(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE, WRONG_SIDE, WRONG_SIDE, [_fill()]]})

    for _ in range(3):
        _round(exchange, host)
    result = _round(exchange, host)

    assert [item["trade_id"] for item in result["repaired"]] == ["T1"]
    assert result["closed_requests"][0]["status"] == "RESOLVED_AUTO"
    assert outstanding_error_requests(host.request_queue) == []
    assert _export(host)["open_requests"] == []


def test_a_request_is_withdrawn_once_someone_writes_the_close_by_hand(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE]})
    for _ in range(3):
        _round(exchange, host)
    with open(host.ledger, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event_type": "trade_close", "trade_id": "T1", "symbol": "PUFFER_USDT"}) + "\n")

    result = _round(exchange, host)

    assert result["closed_requests"] == [
        {"request_id": result["closed_requests"][0]["request_id"], "code": FAILED, "trade_id": "T1",
         "status": "WITHDRAWN"},
    ]
    assert result["candidates"] == []
    assert outstanding_error_requests(host.request_queue) == []


def test_after_a_request_closes_a_recurrence_counts_from_zero(host):
    """Nothing but an escalation resets the count, so a trade whose request
    was closed starts a fresh three-strike count if it diverges again."""
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE]})
    for _ in range(3):
        _round(exchange, host)
    [request] = outstanding_error_requests(host.request_queue)
    record_request_outcome(host.request_queue, request_id=request["request_id"], status="RESOLVED_HUMAN")

    result = _round(exchange, host)

    assert result["failed"][0]["attempt"] == 1
    assert len(_export(host)["notices"]) == 1


# --------------------------------------------------------------------------- #
# R3: a ledger that is no longer clean, or a write that failed
# --------------------------------------------------------------------------- #
def _half_applied(incident_id="verified-close-backfill-T1"):
    return {"event_type": "fill", "trade_id": "T1", "symbol": "PUFFER_USDT",
            "reconciliation": {"incident_id": incident_id}}


def test_repair_traces_in_the_ledger_stop_the_runner_for_good(host):
    _seed(host, _open(), _half_applied())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    before = Path(host.ledger).read_text(encoding="utf-8")

    first = _round(exchange, host)

    assert first["blocked"][0]["reason"] == "the ledger already carries repair records for this trade"
    assert Path(host.ledger).read_text(encoding="utf-8") == before
    [event] = _events(host)
    assert (event["code"], event["risk_tier"]) == (BLOCKED, "R3")
    [request] = outstanding_error_requests(host.request_queue)
    assert (request["code"], request["risk_tier"]) == (BLOCKED, "R3")
    [notice] = _export(host)["notices"]
    assert notice["critical"] is True

    second = _round(exchange, host)
    assert second["awaiting_human"] == [{"trade_id": "T1", "request_id": request["request_id"]}]
    assert exchange.fetches == ["T1"]           # never queried again
    assert len(_events(host)) == 1


def test_a_failed_batch_write_stops_and_leaves_the_ledger_untouched(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    exchange.staging_error = OSError("read-only file system")
    before = Path(host.ledger).read_text(encoding="utf-8")

    result = _round(exchange, host)

    assert "ledger write failed" in result["blocked"][0]["reason"]
    assert Path(host.ledger).read_text(encoding="utf-8") == before
    assert _events(host)[0]["code"] == BLOCKED
    assert exchange.projections == []


def test_an_escalated_failure_that_turns_into_a_stop_is_superseded(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE, WRONG_SIDE, WRONG_SIDE, [_fill()]]})
    for _ in range(3):
        _round(exchange, host)
    exchange.staging_error = OSError("disk full")

    result = _round(exchange, host)

    assert [item["status"] for item in result["closed_requests"]] == ["SUPERSEDED"]
    [request] = outstanding_error_requests(host.request_queue)
    assert request["code"] == BLOCKED


def test_a_blocked_trade_is_withdrawn_once_the_close_is_in_the_ledger(host):
    _seed(host, _open(), _half_applied())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    _round(exchange, host)
    with open(host.ledger, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event_type": "trade_close", "trade_id": "T1", "symbol": "PUFFER_USDT"}) + "\n")

    result = _round(exchange, host)

    assert [item["status"] for item in result["closed_requests"]] == ["WITHDRAWN"]
    assert outstanding_error_requests(host.request_queue) == []


# --------------------------------------------------------------------------- #
# the brake, the export, configuration
# --------------------------------------------------------------------------- #
def test_paused_does_nothing_but_keep_the_export_fresh(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    before = Path(host.ledger).read_text(encoding="utf-8")

    result = run_repair_round(exchange.adapter(), host, environ={"TREND_METEOR_REPAIR_PAUSED": "true"})

    assert result["paused"] is True
    assert result["candidates"] == []
    assert exchange.fetches == []
    assert Path(host.ledger).read_text(encoding="utf-8") == before
    assert _events(host) == []
    assert result["ops_export_written"] is True
    assert _export(host)["project"] == "trend-meteor"


@pytest.mark.parametrize("project, name", [
    ("momentum", "MOMENTUM_REPAIR_PAUSED"), ("seykota", "SEYKOTA_REPAIR_PAUSED"),
    ("trend-meteor", "TREND_METEOR_REPAIR_PAUSED"), ("btc-competition", "BTC_COMPETITION_REPAIR_PAUSED"),
])
def test_one_brake_name_per_strategy(project, name):
    assert pause_env_name(project) == name


@pytest.mark.parametrize("value, paused", [("true", True), ("1", True), (" ON ", True), ("false", False),
                                           ("", False), (None, False)])
def test_brake_parsing(value, paused):
    environ = {} if value is None else {"SEYKOTA_REPAIR_PAUSED": value}
    assert repair_paused("seykota", environ) is paused


def test_an_export_that_cannot_be_written_does_not_break_the_round(host, tmp_path):
    _seed(host, _open())
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    paths = RepairPaths(**{**host.__dict__, "ops_export": str(blocker / "ops_export.json")})
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})

    result = _round(exchange, paths)

    assert result["repaired"] and result["ops_export_written"] is False


def test_a_corrupt_event_log_stops_the_round_before_any_exchange_query(host):
    """The log is evidence: a round that cannot read it must not act on a
    partial view of what it already tried."""
    _seed(host, _open())
    Path(host.fleet_event_log).write_text("{not json\n", encoding="utf-8")
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})

    with pytest.raises(FleetEventLogError):
        _round(exchange, host)
    assert exchange.fetches == []


def test_a_strategy_without_the_runner_codes_is_refused_before_anything_runs(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})

    with pytest.raises(FleetEventLogError, match="no catalog entry for BTC.VERIFIED_CLOSE_AUTO_REPAIRED"):
        _round(exchange, host, project="btc-competition")
    assert exchange.fetches == []
    assert not Path(host.ops_export).exists()


def test_trend_meteor_runs_the_same_round_for_a_pyramided_short(host):
    """Pyramided entry, short side, the strategy's own catalog codes（舊趨勢 2026-11-18 退役，原本用 seykota 的案例改用加密策略）。"""
    entry = {**_open(side="short"), "volume": 27375.0}
    add = {**_open(side="short"), "event_id": "add-1", "volume": 1.0, "fee": 0.0,
           "event_epoch_ms": OPENED_MS + 60_000}
    _seed(host, entry, add)
    exchange = _Exchange(host.ledger, {"T1": [[_fill(side="buy", realized_pnl="23.81712")]]})

    result = _round(exchange, host, project="trend-meteor")

    assert [item["trade_id"] for item in result["repaired"]] == ["T1"]
    assert _events(host)[0]["project"] == "trend-meteor"
    assert read_ledger(host.ledger)[-2]["entry_volume"] == 27376.0
    assert _export(host)["project"] == "trend-meteor"


def test_the_runner_codes_are_catalogued_the_same_for_every_strategy_that_runs_it():
    """The fleet rule: one capability, catalogued identically for each
    strategy using it -- or the rollout register shows one strategy's repair
    activity and hides the other's."""
    catalog = load_error_catalog()
    expected = {REPAIRED: ("MECHANICAL", "R1", "n/a"), FAILED: ("JUDGEMENT", "R2", "n/a"),
                BLOCKED: ("JUDGEMENT", "R3", "n/a"), "VERIFIED_CLOSE_REPAIR_RECURRING": ("JUDGEMENT", "R3", "n/a")}
    assert set(expected) == set(RUNNER_CODES)
    # every strategy that catalogues any runner code, so a second one is held to the same values the moment it appears
    running = {entry["project"] for entry in catalog["entries"] if entry["code"].split(".", 1)[1] in RUNNER_CODES}
    assert "trend-meteor" in running
    for project in running:
        found = {code: catalog_entry(catalog, project, code) for code in RUNNER_CODES}
        assert {code: (e["verdict"], e["risk_tier"], e["resume"]) for code, e in found.items()} == expected, project


def test_catalog_sources_in_this_repo_point_at_the_call_that_emits_the_code():
    """Catalog entries emitted by the runner cite ``trade-alerts/...:line``;
    an edit above that line would otherwise leave the citation pointing at
    some other statement."""
    root = Path(__file__).resolve().parents[1]
    cited = 0
    for entry in load_error_catalog()["entries"]:
        bare = entry["code"].split(".", 1)[1]
        for source in entry["sources"]:
            if not source.startswith("trade-alerts/"):
                continue
            path, _, line = source[len("trade-alerts/"):].rpartition(":")
            lines = (root / path).read_text(encoding="utf-8").splitlines()
            call = " ".join(lines[int(line) - 1:int(line) + 2])
            assert "append_fleet_event(" in call, source
            constant = next(name for module in (repair_runner, unrecorded_fill)
                            for name, value in vars(module).items()
                            if name.startswith("CODE_") and value == bare)
            assert f"code={constant}" in call, source
            cited += 1
    # 舊趨勢（SEY）2026-11-18、動能（MOM）2026-12-04、舊加密（MYC）2026-12-13 退役。
    # btc-competition: UNRECORDED_FILL_CORRECTED and UNRESOLVED (2).
    # v0.30.66: eth-dual-ema: CORRECTED + UNRESOLVED (2).
    # v0.30.25: trend-meteor (V11): 4 runner codes (FAILED from two sites = 5) + CORRECTED + UNRESOLVED = 7.
    # f-30 的待結清標記通知原本只有動能條目引用；現役條目沒有人引用它（現役策略不寫位置對帳標記）。
    # v0.30.68: eth-dual-ema 4 runner codes (FAILED from two sites = 5).
    assert cited == 2 + 7 + 2 + 5


# --------------------------------------------------------------------------- #
# f-12: a kill between opening a request and writing its fleet event
# --------------------------------------------------------------------------- #
class _Killed(BaseException):
    """Stands in for SIGKILL: not an Exception, so no handler swallows it."""


def _kill_on(monkeypatch, code):
    from trade_alerts import repair_runner

    real = repair_runner.append_fleet_event

    def maybe_die(path, **kwargs):
        if kwargs.get("code") == code and (kwargs.get("details") or {}).get("request_id"):
            raise _Killed()
        return real(path, **kwargs)

    monkeypatch.setattr(repair_runner, "append_fleet_event", maybe_die)
    return lambda: monkeypatch.setattr(repair_runner, "append_fleet_event", real)


def test_an_escalation_killed_before_its_notice_is_announced_next_round(host, monkeypatch):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE]})
    _round(exchange, host)
    _round(exchange, host)
    restore = _kill_on(monkeypatch, FAILED)
    with pytest.raises(_Killed):
        _round(exchange, host)  # third failure: request opened, then killed
    [request] = outstanding_error_requests(host.request_queue)
    assert _export(host)["notices"] == []
    restore()

    result = _round(exchange, host)
    assert [r["request_id"] for r in result["replayed"]] == [request["request_id"]]
    replayed = [e for e in _events(host, FAILED) if e["details"].get("replayed")]
    assert len(replayed) == 1 and replayed[0]["details"]["escalated"] is True and replayed[0]["risk_tier"] == "R2"
    [notice] = _export(host)["notices"]
    assert notice["code"] == "MET.VERIFIED_CLOSE_REPAIR_FAILED" and "補發" in notice["text"]
    assert "not this trade's close" in notice["text"]
    assert _round(exchange, host)["replayed"] == [] and len(_export(host)["notices"]) == 1


def test_a_stop_killed_before_its_notice_is_announced_next_round(host, monkeypatch):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]]})
    exchange.staging_error = OSError("read-only file system")
    restore = _kill_on(monkeypatch, BLOCKED)
    with pytest.raises(_Killed):
        _round(exchange, host)
    restore()
    open_now = outstanding_error_requests(host.request_queue)
    assert [r["code"] for r in open_now] == [BLOCKED] and _export(host)["notices"] == []

    result = _round(exchange, host)
    assert [r["code"] for r in result["replayed"]] == [BLOCKED]
    [notice] = _export(host)["notices"]
    assert notice["risk_tier"] == "R3" and "補發" in notice["text"]


def test_a_normally_announced_request_is_never_replayed(host):
    _seed(host, _open())
    exchange = _Exchange(host.ledger, {"T1": [WRONG_SIDE]})
    for _ in range(3):
        _round(exchange, host)
    assert _round(exchange, host)["replayed"] == []
    assert len(_events(host, FAILED)) == 3


# --------------------------------------------------------------------------- #
# g2: automatic repairs that keep happening are announced once
# --------------------------------------------------------------------------- #
RECURRING = "VERIFIED_CLOSE_REPAIR_RECURRING"


def test_a_single_automatic_repair_stays_silent(host):
    _seed(host, _open())
    result = _round(_Exchange(host.ledger, {"T1": [[_fill()]]}), host)
    assert result["recurring"] is None and _events(host, RECURRING) == [] and _export(host)["notices"] == []


def test_the_second_automatic_repair_in_a_week_tells_the_operator_once(host):
    _seed(host, _open("T1", "AAA_USDT"), _open("T2", "BBB_USDT"))
    exchange = _Exchange(host.ledger, {"T1": [[_fill()]], "T2": [[_fill()]]})

    assert _round(exchange, host)["recurring"] is None
    second = _round(exchange, host)

    assert second["recurring"]["count"] == 2 and second["recurring"]["trade_ids"] == ["T1", "T2"]
    [event] = _events(host, RECURRING)
    assert (event["risk_tier"], event["evidence"]["count"]) == ("R3", 2)
    assert event["evidence"]["trade_ids"] == ["T1", "T2"] and event["evidence"]["window_days"] == 7
    assert outstanding_error_requests(host.request_queue) == []   # a notice, not a request
    [notice] = _export(host)["notices"]
    assert notice["code"] == "MET.VERIFIED_CLOSE_REPAIR_RECURRING" and notice["risk_tier"] == "R3"
    assert "trade_id: T1" in notice["text"] and "trade_id: T2" in notice["text"]
    assert "給 AI 的追查指令" in notice["text"]

    third = _round(exchange, host)           # nothing new to repair, and the week is not over
    assert third["recurring"] is None and len(_events(host, RECURRING)) == 1


def test_a_third_repair_inside_the_quiet_week_is_not_announced_again(host):
    _seed(host, _open("T1", "AAA_USDT"), _open("T2", "BBB_USDT"), _open("T3", "CCC_USDT"))
    exchange = _Exchange(host.ledger, {t: [[_fill()]] for t in ("T1", "T2", "T3")})
    for _ in range(3):
        _round(exchange, host)
    assert len(_events(host, REPAIRED)) == 3 and len(_events(host, RECURRING)) == 1


def test_the_notice_comes_again_after_a_quiet_week_if_it_is_still_happening(host):
    from datetime import datetime, timedelta, timezone
    from trade_alerts.fleet_event_log import append_fleet_event, utc_now_iso

    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    stamp = lambda days: utc_now_iso(now - timedelta(days=days))
    for trade_id, days in (("T1", 6.5), ("T2", 6.0)):
        append_fleet_event(host.fleet_event_log, project="trend-meteor", code=REPAIRED, risk_tier="R1",
                           evidence={"trade_id": trade_id}, recorded_at=stamp(days))
    append_fleet_event(host.fleet_event_log, project="trend-meteor", code=RECURRING, risk_tier="R3",
                       recorded_at=stamp(7.2))       # last announced 7.2 days ago: outside the quiet week
    _seed(host)
    result = _round(_Exchange(host.ledger, {}), host, now=now)
    assert result["recurring"]["count"] == 2


def test_the_notice_waits_while_its_own_week_has_not_passed(host):
    from datetime import datetime, timedelta, timezone
    from trade_alerts.fleet_event_log import append_fleet_event, utc_now_iso

    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    stamp = lambda days: utc_now_iso(now - timedelta(days=days))
    for trade_id, days in (("T1", 5), ("T2", 4)):
        append_fleet_event(host.fleet_event_log, project="trend-meteor", code=REPAIRED, risk_tier="R1",
                           evidence={"trade_id": trade_id}, recorded_at=stamp(days))
    append_fleet_event(host.fleet_event_log, project="trend-meteor", code=RECURRING, risk_tier="R3", recorded_at=stamp(3))
    _seed(host)
    assert _round(_Exchange(host.ledger, {}), host, now=now)["recurring"] is None


def test_repairs_older_than_a_week_and_other_strategies_do_not_count(host):
    from datetime import datetime, timedelta, timezone
    from trade_alerts.fleet_event_log import append_fleet_event, utc_now_iso

    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    append_fleet_event(host.fleet_event_log, project="trend-meteor", code=REPAIRED, risk_tier="R1",
                       evidence={"trade_id": "OLD"}, recorded_at=utc_now_iso(now - timedelta(days=8)))
    append_fleet_event(host.fleet_event_log, project="trend-meteor", code=REPAIRED, risk_tier="R1",
                       evidence={"trade_id": "NEW"}, recorded_at=utc_now_iso(now - timedelta(days=1)))
    append_fleet_event(host.fleet_event_log, project="seykota", code=REPAIRED, risk_tier="R1",
                       evidence={"trade_id": "OTHER"}, recorded_at=utc_now_iso(now - timedelta(days=1)))
    _seed(host)
    assert _round(_Exchange(host.ledger, {}), host, now=now)["recurring"] is None


def test_the_quiet_week_holds_under_an_injected_clock_across_rounds(host):
    from datetime import datetime, timedelta, timezone
    from trade_alerts.fleet_event_log import append_fleet_event, utc_now_iso

    now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    for trade_id in ("T1", "T2"):
        append_fleet_event(host.fleet_event_log, project="trend-meteor", code=REPAIRED, risk_tier="R1",
                           evidence={"trade_id": trade_id}, recorded_at=utc_now_iso(now - timedelta(days=1)))
    _seed(host)
    exchange = _Exchange(host.ledger, {})
    assert _round(exchange, host, now=now)["recurring"]["count"] == 2
    assert _round(exchange, host, now=now)["recurring"] is None            # same clock: still quiet
    assert [e["recorded_at"] for e in _events(host, RECURRING)] == [utc_now_iso(now)]
    assert _round(exchange, host, now=now + timedelta(days=7))["recurring"] is None   # repairs aged out of the window


# --------------------------------------------------------------------------- #
# f-30: a pending marker the compare stopped waiting for is announced once
# --------------------------------------------------------------------------- #
PENDING_EXPIRED = "LEDGER_PENDING_EXPIRED"


@pytest.fixture
def trade_pending_catalog(monkeypatch):
    """待結清標記通知是共用修復執行器的功能；唯一收過它的交易型策略（動能）2026-12-04 退役後，現役目錄沒有交易型的
    LEDGER_PENDING_EXPIRED 條目。這裡把退役的條目原文掛到範例策略（mycrypto）名下，功能的覆蓋不跟著消失。"""
    entry = json.loads((Path(__file__).parent / "fixtures" / "retired_mom_ledger_pending_expired.json").read_text("utf-8"))
    catalog = load_error_catalog()
    assert not any(e["code"] == f"MET.{PENDING_EXPIRED}" for e in catalog["entries"])
    catalog["entries"].append({**entry, "code": f"MET.{PENDING_EXPIRED}", "project": "trend-meteor"})
    monkeypatch.setattr(repair_runner, "load_error_catalog", lambda *a, **k: catalog)
    return catalog


def test_a_strategy_without_the_pending_code_keeps_repairing_and_reports_why(host):
    _seed(host)
    _expired_status(host, "T1")
    result = _round(_Exchange(host.ledger, {}), host)
    assert result["pending_expired"] is None and "no catalog entry" in result["pending_expired_error"]
    assert _events(host, PENDING_EXPIRED) == [] and result["ops_export_written"] is True


def _expired_status(host, *markers, value="RECONCILED"):
    Path(host.ledger_status).write_text(json.dumps({
        "value": value,
        "evidence": {"pending_expired": {"max_hours": 24.0, "markers": [
            {"trade_id": t, "symbol": "AAA_USDT", "volume": 1, "event_time": "2026-10-08T00:00:00Z",
             "expired_reason": "waited_over_limit", "since": "2026-10-08T00:00:00Z", "age_hours": 60.0}
            for t in markers]}},
    }), encoding="utf-8")


@pytest.mark.usefixtures("trade_pending_catalog")
def test_an_expired_marker_is_announced_once_with_the_steps(host):
    _seed(host)
    _expired_status(host, "T1")
    exchange = _Exchange(host.ledger, {})
    first = _round(exchange, host)
    assert first["pending_expired"]["trade_ids"] == ["T1"]
    [event] = _events(host, PENDING_EXPIRED)
    assert (event["risk_tier"], event["evidence"]) == ("R3", {"trade_ids": ["T1"]})
    assert outstanding_error_requests(host.request_queue) == []     # a notice, not a request
    [notice] = _export(host)["notices"]
    assert notice["code"] == "MET.LEDGER_PENDING_EXPIRED" and notice["risk_tier"] == "R3"
    assert "交易編號：T1" in notice["text"] and "reconcile_apply.py" in notice["text"]
    assert "給 AI 的追查指令" in notice["text"]
    # the next rounds, the same status: nothing more
    assert _round(exchange, host)["pending_expired"] is None
    assert len(_events(host, PENDING_EXPIRED)) == 1


@pytest.mark.usefixtures("trade_pending_catalog")
def test_a_marker_that_expires_later_gets_its_own_notice(host):
    _seed(host)
    _expired_status(host, "T1")
    exchange = _Exchange(host.ledger, {})
    _round(exchange, host)
    _expired_status(host, "T1", "T2")
    second = _round(exchange, host)
    assert second["pending_expired"]["trade_ids"] == ["T2"]
    assert [e["evidence"]["trade_ids"] for e in _events(host, PENDING_EXPIRED)] == [["T1"], ["T2"]]


def test_no_expired_evidence_means_no_notice_and_no_catalog_lookup(host):
    _seed(host)
    Path(host.ledger_status).write_text(json.dumps({"value": "RECONCILED", "evidence": {}}), encoding="utf-8")
    # a strategy whose catalog has no such code (seykota) must not be disturbed
    result = _round(_Exchange(host.ledger, {}), host)
    assert result["pending_expired"] is None and _events(host, PENDING_EXPIRED) == []
    for bad in ({}, {"evidence": []}, {"evidence": {"pending_expired": []}},
                {"evidence": {"pending_expired": {"markers": [{"trade_id": ""}, "junk", 5]}}}):
        Path(host.ledger_status).write_text(json.dumps(bad), encoding="utf-8")
        assert _round(_Exchange(host.ledger, {}), host)["pending_expired"] is None


@pytest.mark.usefixtures("trade_pending_catalog")
def test_the_notice_names_a_marker_whose_time_cannot_be_read(host):
    _seed(host)
    Path(host.ledger_status).write_text(json.dumps({"value": "RECONCILED", "evidence": {"pending_expired": {
        "max_hours": 24.0, "markers": [{"trade_id": "T9", "symbol": "AAA_USDT", "volume": 1,
                                        "expired_reason": "time_unreadable"}]}}}), encoding="utf-8")
    _round(_Exchange(host.ledger, {}), host)
    [notice] = _export(host)["notices"]
    assert "時間讀不出來" in notice["text"] and "交易編號：T9" in notice["text"]


# review #162: failure isolation, concurrency, and when the notice may be written
@pytest.mark.usefixtures("trade_pending_catalog")
def test_a_log_that_becomes_unreadable_in_the_notice_step_does_not_stop_the_round(host, monkeypatch):
    """The round as a whole still fails loudly on a corrupt event log (the log is evidence; that is
    the existing contract and is untouched).  What this step adds must never be the reason a round
    dies: a read failure inside it is logged and retried next round."""
    import trade_alerts.repair_runner as rr
    from trade_alerts.fleet_event_log import FleetEventLogError
    _seed(host)
    _expired_status(host, "T1")
    real = rr.plan_pending_expired_notice
    monkeypatch.setattr(rr, "plan_pending_expired_notice",
                        lambda *a, **k: (_ for _ in ()).throw(FleetEventLogError("malformed JSON at line 1")))
    result = _round(_Exchange(host.ledger, {}), host)         # must not raise
    assert result["pending_expired"] is None and "FleetEventLogError" in result["pending_expired_error"]
    assert result["ops_export_written"] is True               # the export refresh still ran
    monkeypatch.setattr(rr, "plan_pending_expired_notice", real)
    assert _round(_Exchange(host.ledger, {}), host)["pending_expired"]["trade_ids"] == ["T1"]


@pytest.mark.usefixtures("trade_pending_catalog")
def test_a_failed_append_is_isolated_and_retried(host, monkeypatch):
    import trade_alerts.repair_runner as rr
    _seed(host)
    _expired_status(host, "T1")
    real = rr.append_fleet_event

    def boom(*a, **k):
        if k.get("code") == PENDING_EXPIRED:
            raise OSError("disk full")
        return real(*a, **k)

    monkeypatch.setattr(rr, "append_fleet_event", boom)
    failed = _round(_Exchange(host.ledger, {}), host)
    assert failed["pending_expired"] is None and "disk full" in failed["pending_expired_error"]
    monkeypatch.setattr(rr, "append_fleet_event", real)
    assert _round(_Exchange(host.ledger, {}), host)["pending_expired"]["trade_ids"] == ["T1"]
    assert len(_events(host, PENDING_EXPIRED)) == 1


@pytest.mark.usefixtures("trade_pending_catalog")
def test_concurrent_rounds_announce_a_marker_exactly_once(host):
    import threading
    _seed(host)
    _expired_status(host, "T1", "T2")
    start = threading.Barrier(8)
    errors = []

    def worker():
        try:
            start.wait()
            _round(_Exchange(host.ledger, {}), host)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert [e["evidence"]["trade_ids"] for e in _events(host, PENDING_EXPIRED)] == [["T1", "T2"]]


@pytest.mark.parametrize("value", ["DIVERGED", "PENDING", "UNKNOWN"])
def test_only_a_reconciled_verdict_announces_expired_markers(host, value):
    _seed(host)
    _expired_status(host, "T1", value=value)
    result = _round(_Exchange(host.ledger, {}), host)
    assert result["pending_expired"] is None and _events(host, PENDING_EXPIRED) == []


@pytest.mark.usefixtures("trade_pending_catalog")
def test_a_repeated_trade_id_in_one_status_is_announced_once(host):
    _seed(host)
    _expired_status(host, "T1", "T1")
    assert _round(_Exchange(host.ledger, {}), host)["pending_expired"]["trade_ids"] == ["T1"]
    [event] = _events(host, PENDING_EXPIRED)
    assert event["evidence"]["trade_ids"] == ["T1"] and len(event["details"]["markers"]) == 1


@pytest.mark.usefixtures("trade_pending_catalog")
def test_an_export_failure_after_the_event_does_not_repeat_the_notice(host, monkeypatch):
    import trade_alerts.repair_runner as rr
    _seed(host)
    _expired_status(host, "T1")
    monkeypatch.setattr(rr, "write_ops_export", lambda *a, **k: (_ for _ in ()).throw(OSError("ro fs")))
    first = _round(_Exchange(host.ledger, {}), host)
    assert first["pending_expired"]["trade_ids"] == ["T1"] and first["ops_export_written"] is False
    monkeypatch.undo()
    again = _round(_Exchange(host.ledger, {}), host)
    assert again["pending_expired"] is None and len(_events(host, PENDING_EXPIRED)) == 1
    assert len(_export(host)["notices"]) == 1                 # the export catches up from the log


def test_adapter_flag_opened_at_is_fill_time_decides_whether_a_late_booked_orphan_is_repaired(host):
    import dataclasses
    opened_ms = OPENED_MS                                                # 成交時間；opened_at 寫成同一刻
    late = {**_open(), "opened_at": datetime.fromtimestamp(opened_ms / 1000, timezone.utc).isoformat(), "event_epoch_ms": opened_ms + 10 * 3_600_000}     # 補記：記帳時間晚 10 小時
    fills = [[_fill(time_ms=opened_ms + 3_600_000)]]                     # 平倉成交在成交與記帳之間
    _seed(host, late)
    exchange = _Exchange(host.ledger, {"T1": fills})
    assert RepairAdapter.__dataclass_fields__["opened_at_is_fill_time"].default is False
    refused = run_repair_round(exchange.adapter(), host, paused=False)
    assert refused["repaired"] == [] and [e["event_type"] for e in read_ledger(host.ledger)] == ["trade_open"]
    trusted = dataclasses.replace(exchange.adapter(), opened_at_is_fill_time=True)
    accepted = run_repair_round(trusted, host, paused=False)
    assert [item["trade_id"] for item in accepted["repaired"]] == ["T1"]


def test_the_recurring_plan_is_shared_by_whoever_writes_repairs():
    """v0.30.68: the ETH strategy writes its own repairs and asks the same question the runner does."""
    from datetime import datetime, timezone
    from trade_alerts.repair_runner import (
        CODE_AUTO_REPAIRED, CODE_REPAIR_RECURRING, failures_since_last_escalation, notice_text, plan_recurring_notice,
    )
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)

    def repaired(day, trade):
        return {"project": "eth-dual-ema", "code": CODE_AUTO_REPAIRED, "event_id": f"e{day}",
                "recorded_at": f"2026-12-{day:02d}T00:00:00Z", "evidence": {"trade_id": trade}}

    assert plan_recurring_notice([repaired(18, "t1")], "eth-dual-ema", now) is None
    plan = plan_recurring_notice([repaired(18, "t1"), repaired(19, "t2")], "eth-dual-ema", now)
    assert plan["evidence"]["trade_ids"] == ["t1", "t2"] and "t1" in plan["details"]["notice_text"]
    assert plan_recurring_notice([repaired(18, "t1"), repaired(19, "t2")], "momentum", now) is None
    told = {"project": "eth-dual-ema", "code": CODE_REPAIR_RECURRING, "recorded_at": "2026-12-19T12:00:00Z"}
    assert plan_recurring_notice([repaired(18, "t1"), repaired(19, "t2"), told], "eth-dual-ema", now) is None
    assert plan_recurring_notice([repaired(1, "t1"), repaired(2, "t2")], "eth-dual-ema", now) is None     # outside 7 days
    assert failures_since_last_escalation([], "t1") == 0 and "t1" in notice_text({"trade_id": "t1"}, ["x"], "h")
