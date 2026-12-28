from contextlib import closing
from datetime import UTC, datetime

import httpx
import pytest

import sources
import tracker as t
from deals import Settings, evaluate


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for keylist in sources.KEYS.values():
        for k in keylist:
            monkeypatch.setenv(k, "placeholder")


def usd(value):
    return {"currency": "USD", "value": str(value)}


RAW = {
    "title": "LEGO 10316 Rivendell sealed",
    "price": usd(300),
    "itemId": "v1|123|0",
    "itemWebUrl": "https://www.ebay.com/itm/123",
    "seller": {"username": "example", "feedbackScore": 250, "feedbackPercentage": "99.2"},
    "shippingOptions": [{"shippingCost": usd(0), "type": "PICKUP"}, {"shippingCost": usd(14)}],
    "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK"}],
    "itemLocation": {"country": "US"},
    "buyingOptions": ["FIXED_PRICE"],
    "conditionId": "1000",
}
cfg = Settings(zip_code="10001")
with closing(t.connect(":memory:")) as db:
    item = t.catalog(db)["10316"]


def mock_ebay(req):
    if req.url.path.endswith("token"):
        return httpx.Response(200, json={"access_token": "test"})
    assert "10001" in req.headers["X-EBAY-C-ENDUSERCTX"]
    if req.url.path.endswith("/search"):
        assert "deliveryPostalCode:10001" in req.url.params["filter"]
        return httpx.Response(200, json={"itemSummaries": [RAW]})
    if req.url.path.endswith("/feedback"):
        return httpx.Response(200, json={"feedbackEntries": [{"commentType": "POSITIVE"}]})
    return httpx.Response(200, json=RAW)


def test_ebay():
    with httpx.Client(transport=httpx.MockTransport(mock_ebay)) as client:
        api = sources.Ebay(client, "10001")
        n, o = api.search([item], cfg, "LEGO 10316", "price")[0]
        assert n == "10316" and o.total == 314 and o.comments_checked == 1
        assert evaluate(item, o, cfg).qualifies


def test_sandbox_skips_live_refresh(monkeypatch):
    monkeypatch.setenv("EBAY_CLIENT_ID", "sample-SBX-example")
    monkeypatch.setattr(sources, "ready", lambda name: name == "eBay")
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, cfg)
        t.refresh(db)
        status = db.execute("SELECT status FROM runs WHERE source='eBay'").fetchone()[0]
        assert "Sandbox" in status
        assert not t.listings(db, cfg)


def test_owl_lots_by_id():
    lot = {
        "lot_id": "101",
        "feedback_count": "196",
        "minimum_order": "310.00",
        "minimum_lot_average": "10.00",
        "base_currency": "USD",
        "price": "310.000",
        "lot_condition": "news",
        "set_number": "10316-1",
        "url": "https://example.brickowl.com/store/rivendell",
    }

    def respond(req):
        if req.url.path.endswith("id_lookup"):
            return httpx.Response(200, json={"boids": ["1111"]})
        assert req.url.params["boid"] == "1111"
        return httpx.Response(
            200,
            json={
                "101": lot,
                "102": lot | {"base_currency": "GBP"},
                "103": lot | {"lot_condition": "used"},
                "104": lot | {"set_number": "10316-2"},
                "105": lot | {"minimum_order": "310.01"},
                "106": lot | {"qty": 0},
                "107": lot | {"minimum_lot_average": "400.00"},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        (offer,) = sources.owl(client, item)
        assert offer.price == 310 and offer.url == lot["url"]
        assert offer.feedback_count == 196
        assert offer.feedback is None and offer.positive is None
        assert offer.total is None and not evaluate(item, offer, cfg).qualifies


def test_cached_releases_preserve_manual_prices():
    row = {
        "number": "10316",
        "name": "Rivendell",
        "year": 2023,
        "theme": "Icons",
        "pieces": 6167,
        "LEGOCom": {"US": {"retailPrice": 550}},
        "ageRange": {"min": 18},
    }
    rows = [row, row | {"numberVariant": 0}, row | {"number": "99999", "ageRange": {}}]
    calls = []

    def respond(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"status": "success", "matches": len(rows), "sets": rows})

    with (
        closing(t.connect(":memory:")) as db,
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        with db:
            t.save_item(db, item.model_copy(update={"min_age": None}), 123)
        assert t.add_releases(db, t.brickset_year(db, client, 2023)) == 1
        assert t.add_releases(db, t.brickset_year(db, client, 2023)) == 0
        assert len(calls) == 1
        items = t.catalog(db)
        assert items["10316"] == item
        assert db.execute("SELECT enriched FROM catalog WHERE number='10316'").fetchone()[0] == 123
        assert items["99999"].min_age is None and not items["99999"].verified


@pytest.mark.parametrize(
    "change",
    [
        {"price": {"currency": "EUR", "value": "30"}},
        {"itemEndDate": "2020-05-01T00:00:00Z"},
        {"buyingOptions": ["AUCTION"]},
        {"estimatedAvailabilities": [{"estimatedAvailabilityStatus": "OUT_OF_STOCK"}]},
    ],
)
def test_unsupported(change):
    assert sources.ebay_offer(RAW | change, datetime.now(UTC)) is None


def test_unknown():
    assert sources.ebay_offer(RAW | {"shippingOptions": []}, datetime.now(UTC)).total is None
    assert (
        sources.ebay_offer(RAW | {"additionalFees": [{"amount": usd(3)}]}, datetime.now(UTC)).total
        == 317
    )


def test_apis():
    def fixture(req):
        if req.url.path.endswith("/price"):
            assert req.url.params["country_code"] == "US"
            return {
                "data": {
                    "currency_code": "USD",
                    "new_or_used": "N",
                    "price_detail": [
                        {"unit_price": x, "quantity": q} for x, q in [(100, 1), (200, 1), (10, 8)]
                    ],
                }
            }
        if req.url.path.endswith("getSets"):
            return {
                "status": "success",
                "matches": 1,
                "sets": [
                    {
                        "number": "10316",
                        "name": "Rivendell",
                        "pieces": 6167,
                        "theme": "Icons",
                        "year": 2023,
                        "LEGOCom": {"US": {"retailPrice": 500}},
                    }
                ],
            }
        if req.url.path.endswith("10316-1"):
            return {"data": {"set_number": "10316-1", "retired": False, "retail_price_us": 499.99}}
        if req.url.path.endswith("id_lookup"):
            return [{"boid": "555"}]
        if req.url.path.endswith("availability"):
            return [{"currency": "USD", "lot_id": 1, "price": "315.00"}]
        raise AssertionError

    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=fixture(req)))
    ) as client:
        b = sources.sold(client, item, "Sealed")
        assert b.count == 2 and b.median == 150
        example = next(iter(sources.brickset(client, 2023)))
        assert not example.verified
        assert sources.economy(client, example).msrp == item.msrp
        assert not evaluate(item, sources.owl(client, item)[0], cfg).qualifies


def test_full_refresh(monkeypatch, tmp_path):
    monkeypatch.setattr(t, "HOME", tmp_path)
    monkeypatch.setattr(sources, "ready", lambda name: name == "eBay")
    real = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(mock_ebay), **kw)
    )
    with closing(t.connect()) as db:
        t.save_config(db, cfg)
        assert len(t.sync(db)) == 1
        assert not t.sync(db)
        assert len(t.listings(db, cfg)) == 1
        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kw: real(transport=httpx.MockTransport(lambda req: httpx.Response(403)), **kw),
        )
        t.sync(db)
        assert not t.listings(db, cfg)
        msg = db.execute("select status from runs where source='eBay'").fetchone()[0]
        assert "403" in msg and "placeholder" not in msg


def test_comments_blocked():
    def blocked(req):
        if req.url.path.endswith("/feedback"):
            return httpx.Response(403)
        return mock_ebay(req)

    with httpx.Client(transport=httpx.MockTransport(blocked)) as client:
        _, offer = sources.Ebay(client, "10001").search([item], cfg, "LEGO", "price")[0]
        assert not evaluate(item, offer, cfg).qualifies
