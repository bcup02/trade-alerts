"""f-112: a connection failure's message carries the signed request URL; it must not reach a log, a snapshot or a notice."""
from __future__ import annotations

import json
import logging

import pytest
import requests

from trade_alerts.binance_reconcile_fetch import BinanceReconcileParams, fetch
from trade_alerts.error_text import describe_error, error_message

_URL = "/fapi/v2/balance?timestamp=1&recvWindow=5000&signature=deadbeefcafe"


def _http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} for url: https://x{_URL}", response=response)


@pytest.mark.parametrize(("exc", "expected"), [
    (requests.ConnectionError(f"Max retries exceeded with url: {_URL}"), "ConnectionError: request failed"),
    (requests.ReadTimeout(f"timed out: {_URL}"), "ReadTimeout: request failed"),
    (_http_error(503), "HTTPError: status=503"),
    (RuntimeError(f"wrapped: {_URL}"), "RuntimeError: wrapped: /fapi/v2/balance?timestamp=1&recvWindow=5000&signature=<redacted>"),
    (ValueError("no trade t1"), "ValueError: no trade t1"),
])
def test_describe_error(exc, expected):
    assert describe_error(exc) == expected and "deadbeef" not in error_message(exc)


class _Down:
    def __getattr__(self, name):
        def call(*_a, **_k):
            raise requests.ConnectionError(f"Max retries exceeded with url: {_URL}")
        return call


def test_a_failed_fetch_keeps_no_part_of_the_signed_url(caplog):
    params = BinanceReconcileParams(client=_Down(), account_scope="s", execution_mode="DEMO", environment="testnet",
                                    base_url="x", query_symbols=lambda _p: ["BTCUSDT"])
    with caplog.at_level(logging.WARNING):
        document = fetch(params)
    assert document["fetch_status"]["complete"] is False and document["fetch_status"]["errors"]
    blob = json.dumps(document) + caplog.text
    assert "deadbeef" not in blob and "signature" not in blob and "ConnectionError" in blob
