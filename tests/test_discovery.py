from contextlib import closing
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

import schedule
import sources
import tracker as t
from deals import Benchmark, Offer, Settings, evaluate, issues


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as conn:
        t.save_config(conn, Settings(zip_code="10001"))
        yield conn


def test_windows_and_comparisons(db):
    now = 200 * t.DAY
    item = t.catalog(db)["10316"]
    urls = {"Target": "https://www.target.com", "Walmart": "https://www.walmart.com"}
    for age, price in [(181, 25), (115, 200), (45, 300), (2, 310), (0, 290)]:
        prices = {"Target": (price, 5, 0), "Walmart": (100, None, None)}
        t.save_prices(db, item, prices, urls, "10001", now - t.DAY * age)
    history = t.observations(db, item.number, "Sealed", now, False)
    month, quarter, half = t.price_windows(history, now)
    assert month["Low"] == 295 and month["Average"] == 305 and month["Change"] < 0
    assert quarter["Checks"] == 3 and half["Checks"] == 4 and half["Low"] == 205
    assert t.observations(db, item.number, "Sealed", now, True)[-1][1] == 100
    assert not t.observations(db, item.number, "Complete used", now, False)
    quotes = t.store_quotes(db, t.settings(db), item.number, now)
    assert [e[1].total for e in quotes] == [295, None]
    assert not t.store_quotes(db, Settings(zip_code="90210"), item.number, now)
    assert not t.store_quotes(db, t.settings(db), item.number, now + t.DAY + 1)


def test_explore_filters_before_grouping(db):
    item = t.catalog(db)["10316"]
    prices = {"Target": (300, 30, 0), "Walmart": (315, 0, 0), "Amazon": (295, None, None)}
    urls = {name: "https://example.com" for name in prices}
    now = 100000
    t.save_prices(db, item, prices, urls, "10001", now)
    entries = t.listings(db, t.settings(db), now)

    def search(delivered=False, **filters):
        return t.discounts(entries, {item.number}, now, delivered=delivered, **filters)

    assert [m.offer.market for m in search()] == ["Amazon"]
    assert [m.offer.market for m in search(delivered=True)] == ["Walmart"]
    assert search(markets=["Target"], percent=35)[0].price == 300
    assert not search(delivered=True, markets=["Target"], percent=35)
    assert not search(free_shipping=True, budget=310)
    assert not search(qualified=True)
    assert not t.discounts(entries, {item.number}, now + t.DAY + 1, delivered=False)


def test_explore_refresh_preserves_unrelated_sets(db, monkeypatch):
    monkeypatch.setattr(sources, "ready", lambda name: name == "Brick Owl")

    def offers(client, item):
        return [
            Offer(
                id=item.number,
                market="Brick Owl",
                price=100,
                title=f"LEGO {item.number} {item.name} sealed",
                condition="Sealed",
            )
        ]

    monkeypatch.setattr(sources, "owl", offers)
    t.refresh(db, "10316")
    t.refresh(db, ["10318", "10297"])
    assert {e[0].number for e in t.listings(db, t.settings(db))} == {"10316", "10318", "10297"}
    assert db.execute("SELECT COUNT(*) FROM checked_sets").fetchone()[0] == 3


def test_scores_and_sold_search(db):
    item = t.catalog(db)["10316"]
    offer = Offer(
        id="sample",
        market="eBay",
        title="LEGO 10316 Rivendell sealed",
        price=225,
        seller="sample",
        feedback=300,
        positive=100,
        condition="Sealed",
        domestic=True,
        shipping=0,
        fees=0,
    )
    cfg = t.settings(db)
    sold = Benchmark(median=400, count=12)
    full = evaluate(item, offer, cfg, sold, Decimal(230), Decimal(".12"))
    assert full.score == 100 and full.confidence == "High"
    offer.shipping = Decimal(30)
    assert evaluate(item, offer, cfg, sold, Decimal(230), Decimal(".12")).score < full.score
    offer.shipping = None
    partial = evaluate(item, offer, cfg)
    assert partial.points["Shipping and fees"] is None and partial.confidence == "Low"
    params = parse_qs(urlsplit(sources.sold_url(item, "Sealed")).query)
    assert params["LH_Complete"] == params["LH_Sold"] == ["1"]
    assert "10316" in params["_nkw"][0] and "sealed" in params["_nkw"][0]
    clone = item.model_copy(update={"name": "Clone Scout Walker"})
    assert not issues(clone, "LEGO 10316 Clone Scout Walker sealed", "Sealed")
    assert issues(clone, "LEGO 10316 Clone Scout Walker clone sealed", "Sealed")


def test_item_alerts_rearm_and_deduplicate(db, monkeypatch):
    stamp = 200 * t.DAY
    offer = Offer(
        id="lot",
        market="Brick Owl",
        title="LEGO 10316 Rivendell sealed",
        price=300,
        condition="Sealed",
        concerns=["Check shipping"],
    )

    def check(price):
        offer.price = Decimal(price)
        t.record(db, "10316", offer, "Live", "10001", stamp)
        return t.notify(db, t.listings(db, t.settings(db), stamp), t.watchlist(db), stamp)

    t.save_watch(db, "10316", 330, None)
    assert not check(300)
    t.save_watch(db, "10316", 330, 300)
    sent = []
    monkeypatch.setattr(t, "sync", lambda db, only: check(300))
    monkeypatch.setattr(schedule, "desktop", lambda text: sent.append(text) or True)
    schedule.refresh(db)
    schedule.refresh(db)
    assert len(sent) == 1 and "before shipping" in sent[0]
    assert check(280) and not check(301) and check(299)
    t.remove_watch(db, "10316")
    assert not t.item_targets(db) and not check(290)


@pytest.mark.parametrize("watch", [False, True])
@pytest.mark.parametrize(
    "pieces,price,shipping,expected",
    [
        (200, "5.00", None, False),
        (201, "7.00", None, True),
        (201, "7.01", None, False),
        (201, "6.00", 1, True),
        (201, "6.01", 1, False),
    ],
)
def test_alert_thresholds(db, watch, pieces, price, shipping, expected):
    item = t.catalog(db)["10316"].model_copy(
        update={"pieces": pieces, "msrp": Decimal(10), "verified": False}
    )
    t.save_item(db, item)
    if watch:
        t.save_watch(db, item.number, 9, 9)
    offer = Offer(
        id="sample",
        market="Brick Owl",
        title="LEGO 10316 Rivendell sealed",
        condition="Sealed",
        price=price,
        shipping=shipping,
        fees=0,
    )
    stamp = 200 * t.DAY
    t.record(db, item.number, offer, "Live", "10001", stamp)
    entries = t.listings(db, t.settings(db), stamp)
    alerts = t.notify(db, entries, t.watchlist(db), stamp)
    assert len(alerts) == int(expected)
    if alerts:
        assert "201 pieces" in alerts[0] and "30.0% off" in alerts[0]
        assert "verify MSRP" in alerts[0]
        assert ("before shipping" in alerts[0]) == (shipping is None)
    assert not t.notify(db, entries, t.watchlist(db), stamp)


def test_amazon_rss(db):
    feed = """<rss><channel><item><pubDate>Thu, 01 Jan 1970 00:01:00 GMT</pubDate>
    <description><![CDATA[<tr><td><a href='https://www.amazon.com/dp/B012345678/ref=nosim'>10316</a>
    </td><td>$299.99 (<strike>$499.99</strike>)</td></tr>]]></description></item></channel></rss>"""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=feed))
    with httpx.Client(transport=transport) as client:
        for stamp in (61, 62):
            t.refresh_amazon(db, client, t.catalog(db).values(), "10001", stamp)
        assert t.observations(db, "10316", "Sealed", 62, True) == [(60, Decimal("299.99"))]
        assert not t.observations(db, "10316", "Sealed", 62, False)
        assert not sources.amazon_discounts(client, t.catalog(db), t.DAY + 61)
