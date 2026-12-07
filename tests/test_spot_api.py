"""Unit & API tests for Spot Portfolio & DCA Tracker (/api/spot/* and /spot)."""

from __future__ import annotations

import pytest


def test_spot_api_requires_authentication(unauthenticated_api_client):
    assert unauthenticated_api_client.get("/api/spot/transactions").status_code == 401
    assert unauthenticated_api_client.get("/api/spot/summary").status_code == 401
    assert unauthenticated_api_client.get("/api/spot/transactions/export.csv").status_code == 401
    assert (
        unauthenticated_api_client.post(
            "/api/spot/transactions",
            json={
                "symbol": "BTCIDR",
                "side": "BUY",
                "executed_at": "2026-12-01T10:00:00Z",
                "price_idr": 1500000000,
                "total_idr": 1500000,
            },
        ).status_code
        == 401
    )


def test_spot_page_is_served(api_client):
    resp = api_client.get("/spot")
    assert resp.status_code == 200
    assert "Spot Portfolio" in resp.text


def test_spot_crud_weighted_avg_buy_pnl_and_csv_export(api_client, monkeypatch):
    from app.web import spot_routes

    async def _fake_summaries(force: bool = False):
        return ({"BTCIDR": 1600000000.0, "ETHIDR": 50000000.0, "USDTIDR": 16000.0}, 16000.0)

    monkeypatch.setattr(spot_routes, "fetch_indodax_summaries", _fake_summaries)

    # 1) Buy 0.001 BTC @ Rp 1,400,000,000 (total Rp 1,400,000 + fee Rp 0)
    r1 = api_client.post(
        "/api/spot/transactions",
        json={
            "symbol": "BTC",  # tests normalization BTC -> BTCIDR
            "side": "BUY",
            "executed_at": "2026-12-01T08:00:00Z",
            "price_idr": 1400000000,
            "total_idr": 1400000,
            "fee_idr": 0,
            "notes": "DCA 1",
        },
    )
    assert r1.status_code == 201
    tx1 = r1.json()
    assert tx1["symbol"] == "BTCIDR"
    assert tx1["base_asset"] == "BTC"
    assert tx1["quantity"] == pytest.approx(0.001, abs=1e-9)

    # 2) Buy 0.001 BTC @ Rp 1,600,000,000 (total Rp 1,600,000) -> Avg Buy = Rp 1,500,000,000
    r2 = api_client.post(
        "/api/spot/transactions",
        json={
            "symbol": "BTCIDR",
            "side": "BUY",
            "executed_at": "2026-12-02T08:00:00Z",
            "price_idr": 1600000000,
            "quantity": 0.001,
            "fee_idr": 0,
            "notes": "DCA 2",
        },
    )
    assert r2.status_code == 201
    tx2 = r2.json()
    assert tx2["total_idr"] == pytest.approx(1600000.0)

    # 3) Multi-asset: Buy 0.1 ETH @ Rp 45,000,000
    r3 = api_client.post(
        "/api/spot/transactions",
        json={
            "symbol": "ETH/IDR",
            "side": "BUY",
            "executed_at": "2026-12-03T08:00:00Z",
            "price_idr": 45000000,
            "quantity": 0.1,
            "fee_idr": 0,
            "notes": "ETH spot",
        },
    )
    assert r3.status_code == 201
    assert r3.json()["symbol"] == "ETHIDR"

    # 4) Sell 0.0005 BTC @ Rp 1,700,000,000 (avg cost 1.5B -> cost removed 750,000; proceeds 850,000 -> realized +100,000)
    r4 = api_client.post(
        "/api/spot/transactions",
        json={
            "symbol": "BTCIDR",
            "side": "SELL",
            "executed_at": "2026-12-04T08:00:00Z",
            "price_idr": 1700000000,
            "quantity": 0.0005,
            "fee_idr": 0,
            "notes": "TP sebagian",
        },
    )
    assert r4.status_code == 201

    # Verify summary math
    sum_resp = api_client.get("/api/spot/summary")
    assert sum_resp.status_code == 200
    summary = sum_resp.json()
    assert summary["usdt_idr_rate"] == pytest.approx(16000.0)
    assert len(summary["assets"]) == 2

    btc = next(a for a in summary["assets"] if a["symbol"] == "BTCIDR")
    assert btc["held_quantity"] == pytest.approx(0.0015, abs=1e-9)
    assert btc["avg_buy_price_idr"] == pytest.approx(1500000000.0, abs=1.0)
    assert btc["avg_buy_price_usdt"] == pytest.approx(93750.0, abs=1.0)
    assert btc["cost_basis_idr"] == pytest.approx(2250000.0, abs=1.0)
    # Live 1.6B * 0.0015 = 2,400,000 -> unrealized = +150,000 (+6.67%)
    assert btc["current_value_idr"] == pytest.approx(2400000.0, abs=1.0)
    assert btc["unrealized_pnl_idr"] == pytest.approx(150000.0, abs=1.0)
    assert btc["realized_pnl_idr"] == pytest.approx(100000.0, abs=1.0)

    # Verify PUT edit
    upd = api_client.put(f"/api/spot/transactions/{tx1['id']}", json={"notes": "DCA 1 updated"})
    assert upd.status_code == 200
    assert upd.json()["notes"] == "DCA 1 updated"

    # Verify CSV export
    csv_resp = api_client.get("/api/spot/transactions/export.csv?symbol=BTCIDR")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    csv_text = csv_resp.text
    assert "executed_at_wib,symbol,base_asset,side" in csv_text
    assert "DCA 1 updated" in csv_text
    assert "ETHIDR" not in csv_text

    # Verify DELETE
    del_resp = api_client.delete(f"/api/spot/transactions/{tx2['id']}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted_id"] == tx2["id"]
