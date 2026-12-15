"""g1: unrecorded exchange fills -- correct only a certain duplicate send.

The main scenario is the real 2026-09-21 incident (the h4 fixture): order
1142206692162 was a second send of 1142206675339 under the same clientOrderId,
and the native stop's exit 1144042776223 was never recorded either.  h4 fixed
it by hand; here the handler must reach the same correction on its own.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from trade_alerts import (
    TRADE_CORRECTION_EVENT,
    build_trade_correction,
    UnrecordedFillAdapter,
    UnrecordedFillPaths,
    exchange_ledger_compare,
    load_error_catalog,
    read_ledger,
    run_unrecorded_fill_round,
)
from trade_alerts.error_request_queue import outstanding_error_requests
from trade_alerts.fleet_event_log import read_fleet_events
from trade_alerts.ledger_reconcile import is_paper_event, norm_symbol_plain
from trade_alerts.unrecorded_fill import (
    CODE_CORRECTED,
    CODE_UNRESOLVED,
    LOOKUP_GRACE_MS,
    unrecorded_orders,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "seykota_duplicate_entry_20260921.json").read_text("utf-8")
)
LEDGER = FIXTURE["ledger"]
STATE = FIXTURE["exchange_state"]
NOW = datetime(2026, 9, 24, 5, 30, 30, tzinfo=timezone.utc)
TRADE_B = "BTCUSDT-1142206675339"
DUPLICATE, ORIGINAL, EXIT = "1142206692162", "1142206675339", "1144042776223"
ORDERS_B = {ORIGINAL, DUPLICATE, "1143212109561", EXIT}
CATALOG = load_error_catalog()


def _client_ids(**overrides: str | None) -> dict[str, str | None]:
    ids = {str(f["order_id"]): f"sk-{f['order_id']}" for f in STATE["fills"]}
    ids[DUPLICATE] = ids[ORIGINAL]  # the 09-21 duplicate send
    ids.update(overrides)
    return ids


class Exchange:
    def __init__(self, client_ids: dict[str, str | None], *, fail_lookup: bool = False) -> None:
        self.client_ids = client_ids
        self.fail_lookup = fail_lookup
        self.lookups: list[str] = []

    def client_order_id(self, _symbol: str, order_id: str) -> str | None:
        self.lookups.append(order_id)
        if self.fail_lookup:
            raise ConnectionError("read timed out")
        return self.client_ids.get(order_id)

    def fetch_fills(self, _symbol: str, order_ids: list[str]) -> list[dict]:
        return [dict(f) for f in STATE["fills"] if str(f["order_id"]) in set(order_ids)]


def _setup(tmp_path: Path, ledger=LEDGER) -> UnrecordedFillPaths:
    paths = UnrecordedFillPaths(
        ledger=str(tmp_path / "ledger.jsonl"), ledger_status=str(tmp_path / "ledger_status.json"),
        fleet_event_log=str(tmp_path / "fleet.jsonl"), request_queue=str(tmp_path / "requests.jsonl"),
        evidence_dir=str(tmp_path / "evidence"), ops_export=str(tmp_path / "ops_export.json"),
    )
    Path(paths.ledger).write_text("".join(json.dumps(e) + "\n" for e in ledger), encoding="utf-8")
    status = exchange_ledger_compare(STATE, ledger, is_paper=is_paper_event, norm_symbol=norm_symbol_plain, now=NOW)
    Path(paths.ledger_status).write_text(json.dumps(status), encoding="utf-8")
    return paths


def _trade_adapter(paths: UnrecordedFillPaths, exchange: Exchange, *, append=None, **kw) -> UnrecordedFillAdapter:
    written: list[str] = []

    def append_trade_correction(fields: dict) -> str:
        event_id = f"corr-{len(written) + 1}"
        with open(paths.ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": event_id,
                                 "event_epoch_ms": 1790200000000, **fields}) + "\n")
        written.append(event_id)
        return event_id

    return UnrecordedFillAdapter(
        project="trend-meteor", style="trade", client_ids=True, evidence_source="fixture",
        client_order_id=exchange.client_order_id, fetch_fills=exchange.fetch_fills,
        append_trade_correction=append or append_trade_correction,
        after_trade_correction=lambda fields, event_id: {"queued": event_id},
        owns_client_order_id=kw.pop("owns", lambda cid: cid.startswith("sk-")), **kw,
    )


def _round(adapter, paths, now=NOW):
    return run_unrecorded_fill_round(adapter, paths, catalog=CATALOG, now=now)


def _codes(paths):
    return [e["code"] for e in read_fleet_events(paths.fleet_event_log)]


# --------------------------------------------------------------------------- #
def test_the_fixture_shows_both_unrecorded_orders():
    status = exchange_ledger_compare(STATE, LEDGER, is_paper=is_paper_event, norm_symbol=norm_symbol_plain, now=NOW)
    assert [o["order_id"] for o in unrecorded_orders(status, LEDGER)] == [DUPLICATE, EXIT]


def test_a_certain_duplicate_send_is_corrected_like_the_manual_h4_fix(tmp_path):
    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, Exchange(_client_ids())), paths)

    assert result["unresolved"] == []
    [done] = result["corrected"]
    assert done["trade_id"] == TRADE_B and set(done["order_ids"]) == {DUPLICATE, EXIT}
    correction = [e for e in read_ledger(paths.ledger) if e.get("event_type") == TRADE_CORRECTION_EVENT]
    assert len(correction) == 1
    c = correction[0]
    assert set(c["exchange_order_ids"]) == ORDERS_B
    assert c["reason_code"] == "DUPLICATE_ENTRY_UNRECORDED"
    assert c["corrected"]["exit_volume"] == pytest.approx(0.011)
    assert c["corrected"]["net_pnl"] == pytest.approx(-13.233, abs=5e-4)  # h4: -10.387 -> -13.233
    # R3 notice, no request: the ledger is right; the human chases the bug.
    [event] = read_fleet_events(paths.fleet_event_log)
    assert event["code"] == CODE_CORRECTED and event["risk_tier"] == "R3"
    assert "重複送單" in event["details"]["notice_text"]
    assert event["details"]["post"] == {"queued": "corr-1"}
    assert outstanding_error_requests(paths.request_queue) == []
    assert json.loads(Path(paths.ops_export).read_text())["notices"][0]["code"] == "MET." + CODE_CORRECTED


def _with_hook(adapter, hook):
    return dataclasses.replace(adapter, after_trade_correction=hook)


def _notice_after(hook, tmp_path):
    paths = _setup(tmp_path)
    adapter = _with_hook(_trade_adapter(paths, Exchange(_client_ids())), hook)
    _round(adapter, paths)
    [event] = read_fleet_events(paths.fleet_event_log)
    return event


GOOGLE_LINE = "Google 表的更正沒有排進待派送佇列"


@pytest.mark.parametrize("hook_result", [{"google_intent_error": "ConnectionError: boom"}, {"error": "RuntimeError: boom"}])
def test_f89_a_failed_google_queue_is_said_in_the_notice(tmp_path, hook_result):
    event = _notice_after(lambda fields, event_id: dict(hook_result), tmp_path)
    notice = event["details"]["notice_text"]
    assert GOOGLE_LINE in notice and "帳本已正確" in notice
    assert "boom" not in notice                                # outside text is not copied into the notice
    assert event["details"]["post"] == hook_result              # ...but it stays in the event for the person who investigates


def test_f89_a_hook_that_raises_is_said_in_the_notice_too(tmp_path):
    def hook(fields, event_id):
        raise RuntimeError("queue down")
    event = _notice_after(hook, tmp_path)
    assert GOOGLE_LINE in event["details"]["notice_text"]
    assert event["details"]["post"] == {"error": "RuntimeError: queue down"}
    assert "queue down" not in event["details"]["notice_text"]


@pytest.mark.parametrize("hook_result", [{"google_intent_id": "intent-1"}, {"google_queued": 1}, {}, {"google_intent_error": ""}, {"google_intent_error": None}])
def test_f89_a_queued_or_unreported_google_follow_up_adds_no_line(tmp_path, hook_result):
    event = _notice_after(lambda fields, event_id: dict(hook_result), tmp_path)
    assert GOOGLE_LINE not in event["details"]["notice_text"]


def test_f89_a_spot_notice_says_a_failed_google_queue(tmp_path):
    paths, state = _spot_setup(tmp_path)
    client = {"501": "btc-a", "502": "btc-a"}

    def append_spot_fills(symbol, order_id, fills):
        with open(paths.ledger, "a", encoding="utf-8") as fh:
            for f in fills:
                fh.write(json.dumps({"event_type": "spot_fill", "event_id": f"x{order_id}", "order_id": order_id,
                                     "symbol": symbol, "quantity": f["quantity"]}) + "\n")
        return {"event_ids": [f"x{order_id}"], "google_intent_error": "ConnectionError: boom"}

    adapter = UnrecordedFillAdapter(
        project="btc-competition", style="spot", client_ids=True, evidence_source="fixture",
        client_order_id=lambda _s, oid: client.get(oid),
        fetch_fills=lambda _s, ids: [f for f in state["fills"] if str(f["order_id"]) in ids],
        append_spot_fills=append_spot_fills,
    )
    run_unrecorded_fill_round(adapter, paths, catalog=CATALOG, now=NOW)
    [event] = read_fleet_events(paths.fleet_event_log)
    assert GOOGLE_LINE in event["details"]["notice_text"] and "boom" not in event["details"]["notice_text"]
    assert event["details"]["written"]["google_intent_error"] == "ConnectionError: boom"


def test_the_next_round_finds_nothing_left_to_do(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()))
    _round(adapter, paths)
    again = _round(adapter, paths)  # ledger_status is still the stale DIVERGED one
    assert again["unrecorded_orders"] == [] and again["corrected"] == []
    assert _codes(paths) == [CODE_CORRECTED]


def test_a_hand_placed_order_in_the_same_trade_blocks_the_whole_correction(tmp_path):
    """PR #67 review: the duplicate is certain, but another unrecorded order in
    the trade's window came from the app.  Even if every fill balances, the
    ledger is not written."""
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids(**{EXIT: "web_Xk2pQ9manual"}))
    result = _round(_trade_adapter(paths, exchange), paths)

    assert result["corrected"] == []
    [u] = result["unresolved"]
    assert u["reason_code"] == "UNATTRIBUTED_ORDERS" and set(u["order_ids"]) == {DUPLICATE, EXIT}
    assert not any(e.get("event_type") == TRADE_CORRECTION_EVENT for e in read_ledger(paths.ledger))
    assert _codes(paths) == [CODE_UNRESOLVED]
    [request] = outstanding_error_requests(paths.request_queue)
    assert set(request["details"]["order_ids"]) == {DUPLICATE, EXIT}
    again = _round(_trade_adapter(paths, exchange), paths)  # one incident, one notice
    assert again["unresolved"] == [] and _codes(paths) == [CODE_UNRESOLVED]


def test_without_an_ownership_rule_no_other_order_can_be_folded_in(tmp_path):
    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, Exchange(_client_ids()), owns=None), paths)
    assert result["corrected"] == []
    assert [u["reason_code"] for u in result["unresolved"]] == ["UNATTRIBUTED_ORDERS"]
    assert not any(e.get("event_type") == TRADE_CORRECTION_EVENT for e in read_ledger(paths.ledger))


def test_a_fill_of_unknown_origin_is_never_written(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))  # e.g. placed by hand in the app
    result = _round(_trade_adapter(paths, exchange), paths)

    assert result["corrected"] == []
    assert [(u["order_id"], u["reason_code"]) for u in result["unresolved"]] == [
        (DUPLICATE, "ORIGIN_UNKNOWN"), (EXIT, "ORIGIN_UNKNOWN")]
    assert not any(e.get("event_type") == TRADE_CORRECTION_EVENT for e in read_ledger(paths.ledger))
    assert _codes(paths) == [CODE_UNRESOLVED, CODE_UNRESOLVED]
    assert len(outstanding_error_requests(paths.request_queue)) == 2


def test_an_open_request_is_not_notified_again(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"})))
    _round(adapter, paths)
    again = _round(adapter, paths)
    assert again["unresolved"] == [] and {a["order_id"] for a in again["awaiting_human"]} == {DUPLICATE, EXIT}
    assert len(_codes(paths)) == 2


def test_a_request_is_withdrawn_once_the_ledger_accounts_for_the_order(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))
    _round(_trade_adapter(paths, exchange), paths)
    assert len(outstanding_error_requests(paths.request_queue)) == 2
    # A human corrects it with the manual tool (same builder the handler uses).
    fields = build_trade_correction(read_ledger(paths.ledger), trade_id=TRADE_B, fills=exchange.fetch_fills("", sorted(ORDERS_B)),
                                    reason_code="UNRECORDED_FILL", reason="manual", evidence_source="fixture")
    with open(paths.ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": "manual", **fields}) + "\n")

    result = _round(_trade_adapter(paths, exchange), paths)
    assert {w["order_id"] for w in result["withdrawn"]} == {DUPLICATE, EXIT}
    assert outstanding_error_requests(paths.request_queue) == []


def test_a_duplicate_whose_trade_is_still_open_is_left_to_the_human(tmp_path):
    ledger = [e for e in LEDGER if not (e.get("trade_id") == TRADE_B and e["event_type"] != "trade_open")]
    paths = _setup(tmp_path, ledger)
    result = _round(_trade_adapter(paths, Exchange(_client_ids())), paths)

    assert result["corrected"] == []
    assert result["unresolved"][0]["reason_code"] == "POSITION_OPEN"
    assert "減倉由你決定" in read_fleet_events(paths.fleet_event_log)[0]["details"]["notice_text"]
    assert not any(e.get("event_type") == TRADE_CORRECTION_EVENT for e in read_ledger(paths.ledger))


def test_fills_that_cannot_restate_the_trade_are_left_to_the_human(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids())
    exchange.fetch_fills = lambda _s, ids: [dict(f) for f in STATE["fills"] if str(f["order_id"]) in set(ids) and str(f["order_id"]) != EXIT]
    result = _round(_trade_adapter(paths, exchange), paths)

    assert result["corrected"] == []
    [u] = result["unresolved"]
    assert u["reason_code"] == "NOT_RESTATABLE" and set(u["order_ids"]) == {DUPLICATE, EXIT}
    assert len(outstanding_error_requests(paths.request_queue)) == 1  # one incident, one request


def test_a_strategy_without_client_ids_only_reports(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids())
    adapter = UnrecordedFillAdapter(project="trend-meteor", style="trade", client_ids=False, evidence_source="fixture")
    result = _round(adapter, paths)
    assert [u["reason_code"] for u in result["unresolved"]] == ["NO_CLIENT_IDS", "NO_CLIENT_IDS"]
    assert exchange.lookups == []
    assert {e["code"] for e in read_fleet_events(paths.fleet_event_log)} == {CODE_UNRESOLVED}


def test_a_failed_lookup_is_retried_silently_then_reported(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids(), fail_lookup=True))
    duplicate_fill_ms = next(f["time_ms"] for f in STATE["fills"] if str(f["order_id"]) == DUPLICATE)

    young = datetime.fromtimestamp((duplicate_fill_ms + LOOKUP_GRACE_MS - 60_000) / 1000, timezone.utc)
    first = _round(adapter, paths, now=young)
    assert first["unresolved"] == [] and len(first["deferred"]) == 2
    assert _codes(paths) == []

    later = _round(adapter, paths, now=NOW)
    assert [u["reason_code"] for u in later["unresolved"]] == ["LOOKUP_FAILED", "LOOKUP_FAILED"]


def test_a_failed_lookup_keeps_no_signature_in_requests_events_or_export(tmp_path, caplog):
    class Signed(Exchange):
        def client_order_id(self, _symbol, _order_id):
            raise requests.ConnectionError("url: /fapi/v1/order?signature=deadbeefcafe")

    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, Signed(_client_ids())), paths, now=NOW)

    assert {u["reason_code"] for u in result["unresolved"]} == {"LOOKUP_FAILED"}
    written = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file())
    assert "deadbeef" not in written + caplog.text + repr(result)


def test_a_failed_write_is_reported_and_never_retried(tmp_path):
    paths = _setup(tmp_path)

    def broken(_fields):
        raise OSError("disk full")

    adapter = _trade_adapter(paths, Exchange(_client_ids()), append=broken)
    result = _round(adapter, paths)
    assert [u["reason_code"] for u in result["unresolved"]] == ["WRITE_FAILED"]
    again = _round(adapter, paths)
    assert again["corrected"] == [] and again["unresolved"] == []
    assert _codes(paths) == [CODE_UNRESOLVED]


def test_nothing_happens_unless_the_verdict_is_diverged(tmp_path):
    paths = _setup(tmp_path)
    Path(paths.ledger_status).write_text(json.dumps({"value": "RECONCILED", "evidence": {}}), encoding="utf-8")
    exchange = Exchange(_client_ids())
    result = _round(_trade_adapter(paths, exchange), paths)
    assert result["unrecorded_orders"] == [] and exchange.lookups == []


def test_the_catalog_carries_every_code_an_adapter_can_emit():
    tiers = {e["code"]: e["risk_tier"] for e in CATALOG["entries"]}
    # g1-6: mycrypto gained its own client-order-id scheme on Binance, so it has both codes now.
    for prefix in ("BTC", "MET"):                 # 舊趨勢（SEY）、動能（MOM）已退役，不再在目錄裡
        for code in (CODE_CORRECTED, CODE_UNRESOLVED):
            assert tiers[f"{prefix}.{code}"] == "R3"


def test_an_adapter_that_corrects_must_say_how():
    with pytest.raises(ValueError, match="append_trade_correction"):
        UnrecordedFillAdapter(project="trend-meteor", style="trade", client_ids=True, evidence_source="x",
                              client_order_id=lambda s, o: None, fetch_fills=lambda s, o: [])


# --- spot (btc-competition) -------------------------------------------------- #
def _spot_setup(tmp_path: Path):
    t0 = 1790200000000
    ledger = [{"event_type": "spot_fill", "event_id": "f1", "order_id": "501", "symbol": "ETHUSDT",
               "execution_mode": "LIVE", "event_epoch_ms": t0, "side": "buy", "quantity": 0.1}]
    state = {"schema_version": "reconcile-source/v1", "fetched_at": "2026-09-24T12:00:00Z",
             "fetch_status": {"complete": True, "errors": []}, "positions": [],
             "fills": [{"order_id": 501, "side": "buy", "quantity": 0.1, "price": 2600, "time_ms": t0,
                        "symbol": "ETHUSDT", "commission": 0.1, "commission_asset": "USDT"},
                       {"order_id": 502, "side": "buy", "quantity": 0.1, "price": 2601, "time_ms": t0 + 800,
                        "symbol": "ETHUSDT", "commission": 0.1, "commission_asset": "USDT"}]}
    paths = UnrecordedFillPaths(
        ledger=str(tmp_path / "ledger.jsonl"), ledger_status=str(tmp_path / "ledger_status.json"),
        fleet_event_log=str(tmp_path / "fleet.jsonl"), request_queue=str(tmp_path / "requests.jsonl"),
        evidence_dir=str(tmp_path / "evidence"), ops_export=str(tmp_path / "ops_export.json"),
    )
    Path(paths.ledger).write_text("".join(json.dumps(e) + "\n" for e in ledger), encoding="utf-8")
    status = {"value": "DIVERGED", "evidence": {"unmatched_exchange_fills": [
        {k: state["fills"][1][k] for k in ("order_id", "symbol", "time_ms", "quantity", "price", "side")}]}}
    Path(paths.ledger_status).write_text(json.dumps(status), encoding="utf-8")
    return paths, state


def test_a_spot_duplicate_send_is_recorded_from_its_fills(tmp_path):
    paths, state = _spot_setup(tmp_path)
    client = {"501": "btc-a", "502": "btc-a"}

    def append_spot_fills(symbol, order_id, fills):
        with open(paths.ledger, "a", encoding="utf-8") as fh:
            for f in fills:
                fh.write(json.dumps({"event_type": "spot_fill", "event_id": f"x{order_id}", "order_id": order_id,
                                     "symbol": symbol, "quantity": f["quantity"]}) + "\n")
        return {"event_ids": [f"x{order_id}"]}

    adapter = UnrecordedFillAdapter(
        project="btc-competition", style="spot", client_ids=True, evidence_source="fixture",
        client_order_id=lambda _s, oid: client.get(oid),
        fetch_fills=lambda _s, ids: [f for f in state["fills"] if str(f["order_id"]) in ids],
        append_spot_fills=append_spot_fills,
    )
    result = run_unrecorded_fill_round(adapter, paths, catalog=CATALOG, now=NOW)
    assert [c["order_ids"] for c in result["corrected"]] == [["502"]]
    assert [e["order_id"] for e in read_ledger(paths.ledger) if e["event_type"] == "spot_fill"] == ["501", "502"]
    assert _codes(paths) == [CODE_CORRECTED]


# --- f-13: a recorded id the exchange does not know as an order ----------------

ALGO_ID = "1000000224458885"


class NotFound(Exception):
    """The exchange has no such order (Binance -2013)."""


def _ledger_with_a_native_stop_id():
    """The ledger also records the native trailing stop's *algo* id as an
    ``order_id`` (momentum does).  An ordinary order lookup of it can only say
    "not found"."""
    duplicate_ms = next(f["time_ms"] for f in STATE["fills"] if str(f["order_id"]) == DUPLICATE)
    stop_row = {"event_type": "order_result", "event_id": "algo-row", "symbol": "BTCUSDT", "order_id": ALGO_ID,
                "action": "protective_trailing_stop", "status": "accepted", "trade_id": TRADE_B,
                "event_epoch_ms": duplicate_ms + 1_000}
    return [stop_row, *LEDGER]            # first in the file: the lookup meets it before the real partner


class _AlgoAwareExchange(Exchange):
    def client_order_id(self, symbol: str, order_id: str) -> str | None:
        if order_id == ALGO_ID:
            self.lookups.append(order_id)
            raise NotFound("code -2013: Order does not exist.")
        return super().client_order_id(symbol, order_id)


def test_a_recorded_native_stop_id_does_not_block_a_certain_duplicate_correction(tmp_path):
    paths = _setup(tmp_path, ledger=_ledger_with_a_native_stop_id())
    exchange = _AlgoAwareExchange(_client_ids())
    adapter = _trade_adapter(paths, exchange, order_not_found=lambda exc: isinstance(exc, NotFound))

    result = _round(adapter, paths)

    assert ALGO_ID in exchange.lookups                       # it was looked up, found unknown, skipped
    assert result["deferred"] == [] and result["unresolved"] == []
    [corrected] = result["corrected"]
    assert corrected["trade_id"] == TRADE_B and DUPLICATE in corrected["order_ids"]
    assert _codes(paths) == [CODE_CORRECTED]


def test_without_the_hook_the_same_failure_still_defers_the_whole_round(tmp_path):
    """Back-compat: an adapter that does not say what "not found" looks like
    keeps the old behaviour (retry, then LOOKUP_FAILED)."""
    paths = _setup(tmp_path, ledger=_ledger_with_a_native_stop_id())
    adapter = _trade_adapter(paths, _AlgoAwareExchange(_client_ids()))

    result = _round(adapter, paths)

    assert result["corrected"] == []
    assert "LOOKUP_FAILED" in {u["reason_code"] for u in result["unresolved"]}      # NOW is past the grace


def test_a_network_failure_on_a_recorded_order_still_retries_even_with_the_hook(tmp_path):
    paths = _setup(tmp_path, ledger=_ledger_with_a_native_stop_id())

    class Flaky(_AlgoAwareExchange):
        def client_order_id(self, symbol, order_id):
            if order_id == ALGO_ID:
                raise ConnectionError("read timed out")
            return Exchange.client_order_id(self, symbol, order_id)

    adapter = _trade_adapter(paths, Flaky(_client_ids()), order_not_found=lambda exc: isinstance(exc, NotFound))

    result = _round(adapter, paths)

    assert result["corrected"] == []                          # not "not found": do not guess
    assert "LOOKUP_FAILED" in {u["reason_code"] for u in result["unresolved"]}


# --- f-12: a kill between the durable write and its announcement --------------

class _Killed(BaseException):
    """Stands in for SIGKILL: not an Exception, so no handler can swallow it."""


def _kill_before_announcing(monkeypatch):
    from trade_alerts import unrecorded_fill

    def dies(*_a, **_k):
        raise _Killed()

    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", dies)


def test_a_correction_killed_before_its_notice_is_announced_next_round(tmp_path, monkeypatch):
    from trade_alerts import unrecorded_fill

    paths = _setup(tmp_path)
    replayed_for: list[str] = []
    adapter = _trade_adapter(paths, Exchange(_client_ids()),
                             replay_trade_correction=lambda c: (replayed_for.append(c["event_id"]) or {"queued": c["event_id"]}))
    real = unrecorded_fill.append_fleet_event
    _kill_before_announcing(monkeypatch)
    with pytest.raises(_Killed):
        _round(adapter, paths)
    assert _codes(paths) == []  # the ledger has the correction, nobody was told
    assert any(e.get("event_type") == TRADE_CORRECTION_EVENT for e in read_ledger(paths.ledger))
    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", real)

    result = _round(adapter, paths)
    [event] = read_fleet_events(paths.fleet_event_log)
    assert event["code"] == CODE_CORRECTED and event["risk_tier"] == "R3"
    assert event["details"]["replayed"] is True and event["details"]["correction_event_id"] == "corr-1"
    assert "補發" in event["details"]["notice_text"] and "-13.233" in event["details"]["notice_text"]
    assert set(event["evidence"]["order_ids"]) == {DUPLICATE, EXIT}
    assert replayed_for == ["corr-1"]
    assert [r["code"] for r in result["replayed"]] == ["PROJECTION", CODE_CORRECTED]
    assert json.loads(Path(paths.ops_export).read_text())["notices"][0]["code"] == "MET." + CODE_CORRECTED

    again = _round(adapter, paths)  # idempotent: nothing more to announce
    assert again["replayed"] == [] and replayed_for == ["corr-1"] and _codes(paths) == [CODE_CORRECTED]


def test_a_normally_announced_correction_is_never_replayed(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()), replay_trade_correction=lambda c: pytest.fail("replayed"))
    _round(adapter, paths)
    assert _round(adapter, paths)["replayed"] == [] and _codes(paths) == [CODE_CORRECTED]


def test_an_evidence_file_whose_write_never_happened_is_not_announced(tmp_path):
    paths = _setup(tmp_path)
    Path(paths.evidence_dir).mkdir()
    Path(paths.evidence_dir, "x.json").write_text(json.dumps(
        {"order_ids": [DUPLICATE, EXIT], "duplicate_of": ORIGINAL, "client_order_id": "c", "trade_id": TRADE_B,
         "correction": {"previous": {}, "corrected": {}}}), encoding="utf-8")
    result = _round(_trade_adapter(paths, Exchange(_client_ids(DUPLICATE=None))), paths)
    assert result["replayed"] == []  # ledger does not account for the orders: the normal path runs instead


def test_an_unresolved_request_killed_before_its_notice_is_announced_next_round(tmp_path, monkeypatch):
    from trade_alerts import unrecorded_fill

    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids(DUPLICATE="app-manual-order")), owns=lambda cid: False)
    real = unrecorded_fill.append_fleet_event
    _kill_before_announcing(monkeypatch)
    with pytest.raises(_Killed):
        _round(adapter, paths)
    assert _codes(paths) == [] and len(outstanding_error_requests(paths.request_queue)) >= 1
    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", real)

    result = _round(adapter, paths)
    events = [e for e in read_fleet_events(paths.fleet_event_log) if e["details"].get("replayed")]
    assert events and all(e["code"] == CODE_UNRESOLVED and e["risk_tier"] == "R3" for e in events)
    assert "補發" in events[0]["details"]["notice_text"]
    assert {e["details"]["request_id"] for e in events} == {r["request_id"] for r in outstanding_error_requests(paths.request_queue)}
    assert result["replayed"]
    again = _round(adapter, paths)
    assert [r for r in again["replayed"] if r.get("code") == CODE_UNRESOLVED] == []


def test_a_spot_recording_killed_before_its_notice_is_announced_next_round(tmp_path, monkeypatch):
    from trade_alerts import unrecorded_fill

    paths, state = _spot_setup(tmp_path)
    client = {"501": "btc-a", "502": "btc-a"}

    def append_spot_fills(symbol, order_id, fills):
        with open(paths.ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_type": "spot_fill", "event_id": f"x{order_id}", "order_id": order_id,
                                 "symbol": symbol}) + "\n")
        return {"event_ids": [f"x{order_id}"]}

    adapter = UnrecordedFillAdapter(
        project="btc-competition", style="spot", client_ids=True, evidence_source="fixture",
        client_order_id=lambda _s, oid: client.get(oid),
        fetch_fills=lambda _s, ids: [f for f in state["fills"] if str(f["order_id"]) in ids],
        append_spot_fills=append_spot_fills,
    )
    real = unrecorded_fill.append_fleet_event
    _kill_before_announcing(monkeypatch)
    with pytest.raises(_Killed):
        run_unrecorded_fill_round(adapter, paths, catalog=CATALOG, now=NOW)
    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", real)
    run_unrecorded_fill_round(adapter, paths, catalog=CATALOG, now=NOW)
    [event] = read_fleet_events(paths.fleet_event_log)
    assert event["code"] == CODE_CORRECTED and event["details"]["replayed"] is True
    assert event["evidence"]["order_ids"] == ["502"]


# --- review of #99: replay ordering and identity --------------------------------

def _killed_correction(tmp_path, monkeypatch, hook):
    """A correction in the ledger with no notice yet, plus its adapter."""
    from trade_alerts import unrecorded_fill

    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()), replay_trade_correction=hook)
    real = unrecorded_fill.append_fleet_event
    _kill_before_announcing(monkeypatch)
    with pytest.raises(_Killed):
        _round(adapter, paths)
    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", real)
    return paths, adapter, real


def test_a_kill_between_the_replayed_notice_and_the_hook_cannot_lose_the_hook(tmp_path, monkeypatch):
    from trade_alerts import unrecorded_fill

    calls: list[str] = []
    paths, adapter, real = _killed_correction(tmp_path, monkeypatch, lambda c: (calls.append(c["event_id"]) or {}))
    # the replay's own announcement dies: the hook has already run, the notice is not written
    _kill_before_announcing(monkeypatch)
    with pytest.raises(_Killed):
        _round(adapter, paths)
    monkeypatch.setattr(unrecorded_fill, "append_fleet_event", real)
    assert calls == ["corr-1"] and _codes(paths) == []
    _round(adapter, paths)                               # restart: hook again (idempotent), notice written
    assert calls == ["corr-1", "corr-1"] and _codes(paths) == [CODE_CORRECTED]
    _round(adapter, paths)
    assert calls == ["corr-1", "corr-1"]                 # done: not called again


def test_a_failing_hook_holds_the_notice_back_then_retries_then_announces_with_the_error(tmp_path, monkeypatch):
    import os, time

    state = {"fail": True, "calls": 0}

    def hook(c):
        state["calls"] += 1
        if state["fail"]:
            raise ConnectionError("outbox busy")
        return {"queued": c["event_id"]}

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, hook)
    first = _round(adapter, paths)
    assert _codes(paths) == [] and first["deferred"] and "outbox busy" in first["deferred"][0]["reason"]
    state["fail"] = False
    _round(adapter, paths)                               # transient failure over: hook ok, notice written
    [event] = read_fleet_events(paths.fleet_event_log)
    assert "projection_error" not in event["details"] and state["calls"] == 2


def test_a_hook_that_keeps_failing_still_announces_after_the_grace_period(tmp_path, monkeypatch):
    from datetime import timedelta

    def hook(_c):
        raise ConnectionError("down")

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, hook)
    first = _round(adapter, paths, now=NOW)
    assert _codes(paths) == [] and first["deferred"]
    _round(adapter, paths, now=NOW + timedelta(hours=1))
    assert _codes(paths) == []                                   # still inside the 2 h grace
    _round(adapter, paths, now=NOW + timedelta(hours=2, minutes=1))
    [event] = read_fleet_events(paths.fleet_event_log)
    assert "ConnectionError" in event["details"]["projection_error"]
    assert "ConnectionError" in event["details"]["notice_text"]   # what the operator actually reads
    export = json.loads(Path(paths.ops_export).read_text())
    assert "補排失敗" in export["notices"][0]["text"]


def test_touching_or_postdating_the_evidence_file_cannot_extend_the_deadline(tmp_path, monkeypatch):
    import os
    from datetime import timedelta

    def hook(_c):
        raise ConnectionError("down")

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, hook)
    _round(adapter, paths, now=NOW)                               # first held back at NOW
    future = (NOW + timedelta(days=30)).timestamp()
    for f in Path(paths.evidence_dir).glob("[!r]*.json"):
        os.utime(f, (future, future))                             # touched / set to the future
    _round(adapter, paths, now=NOW + timedelta(hours=3))
    assert _codes(paths) == [CODE_CORRECTED]


def test_a_damaged_first_seen_file_or_a_clock_that_ran_ahead_restarts_the_clock_not_the_notice(tmp_path, monkeypatch):
    from datetime import timedelta

    def hook(_c):
        raise ConnectionError("down")

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, hook)
    _round(adapter, paths, now=NOW + timedelta(days=5))           # recorded "first seen" is in the future
    _round(adapter, paths, now=NOW)
    assert _codes(paths) == []
    _round(adapter, paths, now=NOW + timedelta(hours=3))
    assert _codes(paths) == [CODE_CORRECTED]


def _add_correction(paths, *, event_id, trade_id, order_ids, corrected):
    ev = Path(paths.evidence_dir)
    first = json.loads(next(p for p in sorted(ev.glob("*.json")) if p.name != "replay-first-seen.json").read_text())
    content = dict(first, order_ids=list(order_ids), trade_id=trade_id,
                   correction={"previous": first["correction"]["previous"], "corrected": corrected})
    ev.joinpath(f"{event_id}.json").write_text(json.dumps(content), encoding="utf-8")
    with open(paths.ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": event_id, "trade_id": trade_id,
                             "exchange_order_ids": list(order_ids), "corrected": corrected,
                             "event_epoch_ms": 1790200001000}) + "\n")


def _announced(paths):
    return [e["details"]["correction_event_id"] for e in read_fleet_events(paths.fleet_event_log)]


def test_a_new_correction_sharing_orders_with_an_announced_one_is_still_announced(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()))
    _round(adapter, paths)                                # corr-1 announced normally
    _add_correction(paths, event_id="corr-2", trade_id="OTHER", order_ids=[EXIT, "999"], corrected={"net_pnl": 1.0})
    result = _round(adapter, paths)
    assert _announced(paths) == ["corr-1", "corr-2"] and [r["code"] for r in result["replayed"]] == [CODE_CORRECTED]


def test_a_new_correction_whose_orders_are_a_subset_of_an_announced_one_is_announced(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()))
    _round(adapter, paths)                                # corr-1 covers all of ORDERS_B for trade B
    _add_correction(paths, event_id="corr-2", trade_id="T2", order_ids=[DUPLICATE, EXIT], corrected={"net_pnl": 2.0})
    _round(adapter, paths)
    assert _announced(paths) == ["corr-1", "corr-2"]      # the old superset must not be picked for the new evidence


def test_same_orders_different_trade_or_figures_are_different_corrections(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()))
    _round(adapter, paths)
    _add_correction(paths, event_id="corr-2", trade_id=TRADE_B, order_ids=[DUPLICATE, EXIT], corrected={"net_pnl": 3.0})
    _add_correction(paths, event_id="corr-3", trade_id="T3", order_ids=[DUPLICATE, EXIT], corrected={"net_pnl": 3.0})
    _round(adapter, paths)
    assert sorted(_announced(paths)) == ["corr-1", "corr-2", "corr-3"]
    _round(adapter, paths)
    assert len(_announced(paths)) == 3                    # and nothing is announced twice


# --- review of #99, round 3: state-file hardening and no guessing -----------------

def _failing_hook(_c):
    raise ConnectionError("down")


@pytest.mark.parametrize("junk", ["[]", "null", '"damaged"', "123", "{not json", '{"x": true}'])
def test_a_first_seen_file_of_any_shape_never_blocks_the_notice(tmp_path, monkeypatch, junk):
    from datetime import timedelta

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, _failing_hook)
    Path(paths.evidence_dir, "replay-first-seen.json").write_text(junk, encoding="utf-8")
    _round(adapter, paths, now=NOW)
    assert _codes(paths) == []                                   # restarted clock, still held back
    _round(adapter, paths, now=NOW + timedelta(hours=2, minutes=1))
    assert _codes(paths) == [CODE_CORRECTED]


def test_a_first_seen_file_that_cannot_be_written_announces_instead_of_waiting_for_ever(tmp_path, monkeypatch):
    from trade_alerts import unrecorded_fill

    paths, adapter, _ = _killed_correction(tmp_path, monkeypatch, _failing_hook)

    def refuse(*_a, **_k):
        raise PermissionError("read-only")

    monkeypatch.setattr(unrecorded_fill, "atomic_write", refuse)
    _round(adapter, paths, now=NOW)
    [event] = read_fleet_events(paths.fleet_event_log)
    assert "PermissionError" in event["details"]["projection_error"] and "不再等待" in event["details"]["notice_text"]


def test_a_manual_fix_or_incomplete_evidence_is_reported_not_guessed(tmp_path):
    paths = _setup(tmp_path)
    adapter = _trade_adapter(paths, Exchange(_client_ids()))
    _round(adapter, paths)
    ev = Path(paths.evidence_dir)
    first = json.loads(next(p for p in sorted(ev.glob("*.json"))).read_text())
    # two unannounced candidates, evidence without corrected figures
    for eid, pnl in (("corr-old", 1.0), ("corr-new", 2.0)):
        with open(paths.ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": eid, "trade_id": "T1",
                                 "exchange_order_ids": [DUPLICATE, EXIT, "77"], "corrected": {"net_pnl": pnl}}) + "\n")
    ev.joinpath("x.json").write_text(json.dumps(dict(first, trade_id="T1", correction={"previous": {}})), encoding="utf-8")
    result = _round(adapter, paths)
    assert _announced(paths) == ["corr-1"]                       # nothing picked for the incomplete evidence
    assert any(r.get("evidence_path", "").endswith("x.json") and "error" in r for r in result["replayed"])


# --- f-50: the trade's newest fills may not be listed yet --------------------- #
NEWEST_B_MS = 1790172695572   # the trade_close event of TRADE_B: the newest thing known about the trade


class _ExitNotListedYet(Exchange):
    """The exit order's fills are missing from the exchange read, as when the snapshot skipped fresh fills."""

    def fetch_fills(self, _symbol: str, order_ids: list[str]) -> list[dict]:
        return [f for f in super().fetch_fills(_symbol, order_ids) if str(f["order_id"]) != EXIT]


def _at(offset_minutes: float) -> datetime:
    return datetime.fromtimestamp(NEWEST_B_MS / 1000 + offset_minutes * 60, tz=timezone.utc)


def test_a_trade_that_is_not_flat_while_its_newest_fills_are_young_waits_instead_of_opening_a_request(tmp_path):
    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, _ExitNotListedYet(_client_ids())), paths, now=_at(10))

    assert result["unresolved"] == [] and result["corrected"] == []
    assert any("settle" in d["reason"] for d in result["deferred"])
    assert _codes(paths) == [] and outstanding_error_requests(paths.request_queue) == []
    assert not [e for e in read_ledger(paths.ledger) if e.get("event_type") == TRADE_CORRECTION_EVENT]


def test_the_wait_ends_and_the_request_opens_when_the_trade_is_still_not_flat(tmp_path):
    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, _ExitNotListedYet(_client_ids())), paths, now=_at(25))

    [item] = result["unresolved"]
    assert item["reason_code"] == "NOT_RESTATABLE" and result["deferred"] == []
    assert _codes(paths) == [CODE_UNRESOLVED] and len(outstanding_error_requests(paths.request_queue)) == 1


def test_a_young_trade_is_corrected_in_the_next_round_once_the_fills_are_listed(tmp_path):
    paths = _setup(tmp_path)
    waiting = _round(_trade_adapter(paths, _ExitNotListedYet(_client_ids())), paths, now=_at(10))
    assert waiting["corrected"] == [] and waiting["unresolved"] == []

    done = _round(_trade_adapter(paths, Exchange(_client_ids())), paths, now=_at(20))

    [fixed] = done["corrected"]
    assert fixed["trade_id"] == TRADE_B and done["unresolved"] == []
    assert _codes(paths) == [CODE_CORRECTED]


def test_only_a_not_flat_error_waits_a_failed_exchange_read_does_not(tmp_path):
    class _Broken(Exchange):
        def fetch_fills(self, _symbol, _order_ids):
            raise ConnectionError("read timed out")

    paths = _setup(tmp_path)
    result = _round(_trade_adapter(paths, _Broken(_client_ids())), paths, now=_at(10))

    [item] = result["unresolved"]
    assert item["reason_code"] == "NOT_RESTATABLE" and result["deferred"] == []


# -- v0.30.66: a label for strategies with more than one book; a price the source did not give --------------------------
def _notices(paths):
    return [e["details"]["notice_text"] for e in read_fleet_events(paths.fleet_event_log)]


def test_a_labelled_adapter_says_where_in_the_notices_and_keeps_it_on_the_request(tmp_path):
    paths = _setup(tmp_path)
    _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"})), label="28/55 線"), paths)
    assert all("位置: 28/55 線" in text for text in _notices(paths))
    assert all(r["details"]["label"] == "28/55 線" for r in outstanding_error_requests(paths.request_queue))


def test_a_labelled_correction_notice_says_where(tmp_path):
    paths = _setup(tmp_path)
    _round(_trade_adapter(paths, Exchange(_client_ids()), label="12/20 線"), paths)
    [text] = _notices(paths)
    assert "位置: 12/20 線" in text


def test_without_a_label_nothing_is_added(tmp_path):
    paths = _setup(tmp_path)
    _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))), paths)
    assert not any("位置:" in text for text in _notices(paths))
    assert not any("label" in r["details"] for r in outstanding_error_requests(paths.request_queue))


def test_a_fill_without_a_price_is_not_shown_as_none(tmp_path):
    paths = _setup(tmp_path)
    status = json.loads(Path(paths.ledger_status).read_text(encoding="utf-8"))
    for fill in status["evidence"]["unmatched_exchange_fills"]:
        fill["price"] = None
    Path(paths.ledger_status).write_text(json.dumps(status), encoding="utf-8")
    _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))), paths)
    assert all("價格未取得" in text and "@ None" not in text for text in _notices(paths))


# -- v0.30.66: two books of one strategy share the request queue and the event log ----------------------------------
def _two_books(tmp_path):
    """The same exchange order ids in two ledgers, one request queue and one event log."""
    import dataclasses
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, b = _setup(tmp_path / "a"), _setup(tmp_path / "b")
    b = dataclasses.replace(b, fleet_event_log=a.fleet_event_log, request_queue=a.request_queue, ops_export=a.ops_export)
    return a, b


def _requests(paths, label):
    return [r for r in outstanding_error_requests(paths.request_queue) if (r["evidence"].get("label") or "") == label]


def test_two_labelled_books_with_the_same_order_ids_each_get_their_own_request(tmp_path):
    a, b = _two_books(tmp_path)
    ids = _client_ids(**{DUPLICATE: "web_manual_123"})
    _round(_trade_adapter(a, Exchange(ids), label="28/55"), a)
    result = _round(_trade_adapter(b, Exchange(ids), label="12/20"), b)
    assert len(result["unresolved"]) == 2 and result["awaiting_human"] == []         # not taken for the other book's
    assert len(_requests(a, "28/55")) == 2 and len(_requests(a, "12/20")) == 2
    assert len({r["fingerprint"] for r in outstanding_error_requests(a.request_queue)}) == 4


def test_a_book_withdraws_only_its_own_requests(tmp_path):
    a, b = _two_books(tmp_path)
    ids = _client_ids(**{DUPLICATE: "web_manual_123"})
    exchange = Exchange(ids)
    _round(_trade_adapter(a, exchange, label="28/55"), a)
    _round(_trade_adapter(b, exchange, label="12/20"), b)
    fields = build_trade_correction(read_ledger(a.ledger), trade_id=TRADE_B, fills=exchange.fetch_fills("", sorted(ORDERS_B)),
                                    reason_code="UNRECORDED_FILL", reason="manual", evidence_source="fixture")
    with open(a.ledger, "a", encoding="utf-8") as fh:                  # only book A's ledger is corrected
        fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": "manual", **fields}) + "\n")
    result = _round(_trade_adapter(a, exchange, label="28/55"), a)
    assert {w["order_id"] for w in result["withdrawn"]} == {DUPLICATE, EXIT}
    assert _requests(a, "28/55") == [] and len(_requests(a, "12/20")) == 2
    again = _round(_trade_adapter(b, exchange, label="12/20"), b)
    assert again["withdrawn"] == [] and len(again["awaiting_human"]) == 2


def test_a_replayed_notice_keeps_the_place_of_the_request_it_came_from(tmp_path):
    a, b = _two_books(tmp_path)
    _round(_trade_adapter(a, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"})), label="28/55"), a)
    Path(a.fleet_event_log).unlink()                                    # killed before the events were written
    _round(_trade_adapter(b, Exchange(_client_ids()), label="12/20"), b)  # the other book's round announces them
    texts = [e["details"]["notice_text"] for e in read_fleet_events(a.fleet_event_log) if e["code"] == CODE_UNRESOLVED]
    assert texts and all("位置: 28/55" in t for t in texts)


def test_a_request_for_several_orders_waits_until_all_of_them_are_accounted(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids(**{EXIT: "web_manual_123"}))        # the duplicate is certain, the exit is not ours
    result = _round(_trade_adapter(paths, exchange), paths)
    (request,) = outstanding_error_requests(paths.request_queue)
    assert request["details"]["reason_code"] == "UNATTRIBUTED_ORDERS" and set(request["details"]["order_ids"]) == {DUPLICATE, EXIT}
    with open(paths.ledger, "a", encoding="utf-8") as fh:               # the ledger comes to hold one of the two
        fh.write(json.dumps({"event_type": "trade_close", "order_id": request["evidence"]["order_id"], "source": "manual",
                             "trade_id": "x", "symbol": "BTCUSDT", "event_epoch_ms": 1790200000000}) + "\n")
    half = _round(_trade_adapter(paths, exchange), paths)
    assert half["withdrawn"] == [] and len(outstanding_error_requests(paths.request_queue)) == 1
    with open(paths.ledger, "a", encoding="utf-8") as fh:
        other = ({DUPLICATE, EXIT} - {request["evidence"]["order_id"]}).pop()
        fh.write(json.dumps({"event_type": "trade_close", "order_id": other, "source": "manual", "trade_id": "y",
                             "symbol": "BTCUSDT", "event_epoch_ms": 1790200000000}) + "\n")
    done = _round(_trade_adapter(paths, exchange), paths)
    assert len(done["withdrawn"]) == 1 and outstanding_error_requests(paths.request_queue) == []


def test_without_a_label_the_request_fingerprint_is_what_it_always_was(tmp_path):
    from trade_alerts.error_request_queue import request_fingerprint
    paths = _setup(tmp_path)
    _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))), paths)
    for request in outstanding_error_requests(paths.request_queue):
        assert request["evidence"] == {"order_id": request["evidence"]["order_id"]}
        assert request["fingerprint"] == request_fingerprint(request["project"], request["code"], request["evidence"])


BOOKING = frozenset({"trade_open", "trade_close"})


def _note(paths, kind, order_id, **more):
    with open(paths.ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event_type": kind, "event_id": f"note-{kind}-{order_id}", "order_id": order_id, **more}) + "\n")


def test_by_default_any_event_naming_an_order_accounts_for_it(tmp_path):
    paths = _setup(tmp_path)
    _note(paths, "ownership_dispute", DUPLICATE)
    result = _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))), paths)
    assert DUPLICATE not in result["unrecorded_orders"]                     # the old behaviour stays the default


def test_a_note_that_books_nothing_does_not_account_for_an_order_when_the_adapter_says_so(tmp_path):
    paths = _setup(tmp_path)
    _note(paths, "ownership_dispute", DUPLICATE)
    _note(paths, "unknown_event", EXIT)
    result = _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"})), order_id_events=BOOKING), paths)
    assert set(result["unrecorded_orders"]) == {DUPLICATE, EXIT} and len(result["unresolved"]) == 2


def test_a_correction_with_an_order_id_of_its_own_accounts_only_for_its_exchange_order_ids(tmp_path):
    paths = _setup(tmp_path)
    _note(paths, TRADE_CORRECTION_EVENT, DUPLICATE, exchange_order_ids=[])
    result = _round(_trade_adapter(paths, Exchange(_client_ids(**{DUPLICATE: "web_manual_123"})), order_id_events=BOOKING), paths)
    assert DUPLICATE in result["unrecorded_orders"]


def test_a_request_is_not_withdrawn_for_a_note_but_is_for_a_booked_row(tmp_path):
    paths = _setup(tmp_path)
    exchange = Exchange(_client_ids(**{DUPLICATE: "web_manual_123"}))
    _round(_trade_adapter(paths, exchange, order_id_events=BOOKING), paths)
    assert len(outstanding_error_requests(paths.request_queue)) == 2
    _note(paths, "ownership_dispute", DUPLICATE)
    _note(paths, "ownership_dispute", EXIT)
    kept = _round(_trade_adapter(paths, exchange, order_id_events=BOOKING), paths)
    assert kept["withdrawn"] == [] and len(outstanding_error_requests(paths.request_queue)) == 2
    fields = build_trade_correction(read_ledger(paths.ledger), trade_id=TRADE_B, fills=exchange.fetch_fills("", sorted(ORDERS_B)),
                                    reason_code="UNRECORDED_FILL", reason="manual", evidence_source="fixture")
    with open(paths.ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event_type": TRADE_CORRECTION_EVENT, "event_id": "manual", **fields}) + "\n")
    done = _round(_trade_adapter(paths, exchange, order_id_events=BOOKING), paths)
    assert {w["order_id"] for w in done["withdrawn"]} == {DUPLICATE, EXIT}


def _original_as_a_note(kind):
    return [dict(e, event_type=kind) if str(e.get("order_id")) == ORIGINAL else e for e in LEDGER]


def test_a_note_with_the_same_symbol_time_and_client_id_is_no_partner_of_a_duplicate_send(tmp_path):
    ledger = _original_as_a_note("ownership_dispute")
    exchange = Exchange(_client_ids())
    paths = _setup(tmp_path, ledger)
    by_default = _round(_trade_adapter(paths, exchange), paths)
    assert by_default["unresolved"][0]["reason_code"] == "NOT_RESTATABLE"      # the default finds the note's order the partner
    other = tmp_path / "b"
    other.mkdir()
    paths = _setup(other, ledger)
    result = _round(_trade_adapter(paths, exchange, order_id_events=BOOKING), paths)
    assert result["corrected"] == [] and {u["reason_code"] for u in result["unresolved"]} == {"ORIGIN_UNKNOWN"}   # no partner at all
