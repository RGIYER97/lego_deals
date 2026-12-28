import json
from contextlib import closing
from time import time

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import discovery as d
import ebay_history as history
import finder as f
import tracker as t
from deals import AlertRules, Benchmark, D, Settings

NOW = 1800000000
CFG = Settings(zip_code="10001")
URL = "https://www.ebay.com/itm/123456789012"


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, CFG)
        yield db


def card(
    amount="300.00", shipping="incl. $8.09 shipping", url=URL, age="42 seconds", number="10316"
):
    return f"""<article class="deal-card">
        <a class="deal-setnum" href="https://brickdiscounts.com/sets/{number}/">{number}</a>
        <div class="deal-media"><img alt="LEGO Sample {number}"></div>
        <span class="retailer">eBay</span><span class="deal-price">${amount}</span>
        <span class="deal-asof">Checked {age} ago</span><span class="deal-ship">{shipping}</span>
        <a class="deal-cta" href="{url}?ref=tracker">See offer</a></article>"""


def feed(db, html=None, screen=URL):
    def handler(req):
        assert req.url.host == "brickdiscounts.com"
        if str(req.url) == d.EBAY_DEALS:
            if not screen:
                return httpx.Response(503)
            text = (
                '<p class="ebay-deals__intro">from sellers with 98%+ positive feedback</p>'
                + card(url=screen)
            )
        else:
            text = html or card()
        return httpx.Response(200, text=text)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return list(d.brickdiscounts(client, t.catalog(db), NOW))


def test_shipping_and_feedback_are_estimates_not_verified_quotes(db):
    ((stamp, o),) = feed(db)
    assert stamp == NOW - 42 and o.url == URL
    assert o.price == D("291.91") and o.us_shipping == D("8.09") and o.known_cost == 300
    assert o.shipping is None and o.total is None
    assert o.reported_positive_floor == 98 and o.positive is None
    t.record(db, "10316", o, "BrickDiscounts", CFG.zip_code, stamp)
    entries = t.listings(db, CFG, NOW)
    (match,) = f.offers(entries, NOW, CFG)
    assert match.result.reliability == "98%+ reported" and not match.result.reliable
    assert match.result.evidence["Seller evidence"] == 0 and not match.result.qualifies
    assert match.with_allowance(D(12)).display_cost == D("303.91")
    assert match.with_allowance(D(4)).display_cost == 300
    assert f.checkout_total(match, 2) == 302
    assert f.shortlist([match], CFG, f.Filters(shipping_shown=True, screened=True))
    assert not f.shortlist([match], CFG, f.Filters(delivered=True))
    assert not f.shortlist([match], CFG, f.Filters(trusted=True))
    assert not t.discounts(entries, ["10316"], NOW, delivered=True)
    assert not t.notify(db, entries, {"10316": D(350)}, NOW)
    assert not list(f.offers(entries, NOW + 6 * t.HOUR, CFG))
    assert not t.notify(db, entries, {}, NOW + 6 * t.HOUR)


@pytest.mark.parametrize("screen", [None, "https://www.ebay.com/itm/987654321987"])
def test_screening_requires_exact_listing_and_available_feed(db, screen):
    ((_, o),) = feed(db, card(shipping="Free shipping"), screen)
    assert o.known_cost == o.price == 300 and o.us_shipping == 0 and o.shipping is None
    assert o.reported_positive_floor is None


@pytest.mark.parametrize(
    "html",
    [
        card(shipping="incl. $320 shipping"),
        card(shipping="from $19 shipping"),
        card(age="6 hours"),
        card(url="https://www.ebay.com.example.org/itm/123456789012"),
        card().replace("LEGO Sample 10316", "LEGO Sample 10101"),
        card().replace("/sets/10316/", "/sets/10317/"),
    ],
)
def test_ignores_unsafe_or_mismatched_reports(db, html):
    assert not feed(db, html)


def test_follow_real_pagination_and_never_follow_offsite_links(db):
    def page(req):
        assert req.url.host == "brickdiscounts.com"
        if str(req.url) == d.EBAY_DEALS:
            return httpx.Response(200, text="Unknown policy")
        index = int(req.url.params.get("bd_page", 1))
        body = card(number=["10316", "10318", "10294"][index - 1])
        if index < 3:
            body += f'<a rel="next" href="https://brickdiscounts.com/?bd_page={index + 1}">Next</a>'
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(page)) as c:
        rows = list(d.brickdiscounts(c, t.catalog(db), NOW))
        assert [o.id for _, o in rows] == ["10316", "10318", "10294"]
        assert all(o.reported_positive_floor is None for _, o in rows)
    with pytest.raises(ValueError, match="pagination"):
        feed(db, card() + '<a rel="next" href="https://outside.example/">Next</a>')


def chart(stamp, number="10316", days=14):
    today = history.day_number(stamp)
    points = [[today - i, 35000] for i in range(1, days + 1)]
    points[0][1] = 30000
    points.extend([[today, 100], [today + 1, 100], [today - 91, 100]])
    data = json.dumps(
        {
            "charts": [
                {"key": "lego", "ebay": False, "p": []},
                {"key": "ebay", "ebay": True, "p": points},
            ]
        }
    )
    return f"""<h1><span class="setpage__num">{number}</span></h1>
        <p class="pchart__note">Lowest new, buy-it-now eBay listing each day, shipping included, from sellers with 98%+ feedback.</p>
        <script type="application/json" class="pchart-data">{data}</script>"""


def cache(db, stamp=NOW, **kwargs):
    def page(req):
        return httpx.Response(200, text=chart(stamp, **kwargs))

    with httpx.Client(transport=httpx.MockTransport(page)) as c:
        return history.refresh(db, c, ["10316"], stamp)


def test_history_window_needs_fourteen_completed_days_and_expires(db):
    cache(db, days=13)
    assert not history.windows(db, NOW)
    cache(db, NOW + t.DAY)
    prices = history.windows(db, NOW + t.DAY)["10316"]
    assert len(prices) == 14 and min(prices.values()) == 300
    assert not history.windows(db, NOW + 9 * t.DAY)


def test_history_cache_avoids_repeats_keeps_last_good_data(db):
    cache(db)
    before = db.execute("SELECT points FROM ebay_history").fetchone()[0]
    assert cache(db, NOW + 10).startswith("0 checked")
    assert "1 failed" in cache(db, NOW + t.DAY, number="99999")
    assert db.execute("SELECT points FROM ebay_history").fetchone()[0] == before


def test_low_alert_filter_and_sales_priority(db):
    cache(db)
    ((_, o),) = feed(db)
    cfg = Settings(zip_code=CFG.zip_code, alerts=AlertRules(ebay_low_only=True))
    t.save_config(db, cfg)

    def record(offer):
        t.record(db, "10316", offer, "BrickDiscounts", cfg.zip_code, NOW)
        return t.listings(db, cfg, NOW)

    higher = record(o.model_copy(update={"price": o.price + 1}))
    assert not t.notify(db, higher, {}, NOW)
    assert not f.shortlist(f.offers(higher, NOW, cfg), cfg, f.Filters(ebay_low=True))
    low = record(o)
    r = low[0][2]
    assert r.at_ebay_low and r.ebay_low == 300 and r.ebay_typical == 350
    assert r.comparison_store == "eBay history" and r.points["Market comparison"] == 7
    (message,) = t.notify(db, low, {}, NOW)
    assert "prior eBay low" in message and "$8.09 estimated US shipping" in message
    assert not t.notify(db, low, {}, NOW)
    db.execute(
        "INSERT INTO benchmarks VALUES (?,?,?,?)",
        ("10316", o.condition, NOW, Benchmark(median=450, count=12).model_dump_json()),
    )
    sold = record(o)[0][2]
    assert sold.points["Market comparison"] == 20 and not sold.comparison_store


def test_view_history_and_save_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    stamp = int(time())
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        cache(db, stamp)
        ((_, o),) = feed(db)
        t.record(db, "10316", o, "BrickDiscounts", CFG.zip_code, stamp)
        f.save_search(
            db,
            "eBay",
            f.Filters(
                shipping_shown=True, screened=True, ebay_low=True, sort="Below typical eBay price"
            ),
        )
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=25).run()
    app.button(key="load_search_eBay").click().run()
    assert all(
        app.checkbox(key="find_" + k).value for k in ("screened", "shipping_shown", "ebay_low")
    )
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    assert any(m.label == "Median daily low" and m.value == "$350.00" for m in app.metric)
    assert any("US shipping estimate" in el.value for el in app.text)


def test_focused_refresh_isolated_and_skips_notifications(db, monkeypatch, tmp_path):
    monkeypatch.setattr(t, "HOME", tmp_path)
    ((_, offer),) = feed(db)
    other = offer.model_copy(
        update={"market": "Target", "us_shipping": None, "reported_positive_floor": None}
    )
    t.record(db, "10316", other, "Manual", CFG.zip_code, NOW)
    monkeypatch.setattr(t, "time", lambda: NOW)

    def page(req):
        assert req.url.host == "brickdiscounts.com"
        if req.url.path.startswith("/sets/"):
            return httpx.Response(200, text=chart(NOW))
        return httpx.Response(200, text=card())

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(page), **kw)
    )
    assert "1 reported" in t.refresh_brickdiscounts(db)
    assert len(history.windows(db, NOW)) == 1
    assert db.execute("SELECT count(*) FROM offers").fetchone()[0] == 2
    assert not db.execute("SELECT * FROM notices").fetchall()
    assert not db.execute("SELECT * FROM finder_visit").fetchall()


def test_known_cost_explore_uses_included_shipping(db):
    ((_, o),) = feed(db)
    t.record(db, "10316", o, "BrickDiscounts", CFG.zip_code, NOW)
    entries = t.listings(db, CFG, NOW)
    assert not t.discounts(
        entries, ["10316"], NOW, delivered=False, use_known_cost=True, budget=299
    )
    (item,) = t.discounts(entries, ["10316"], NOW, delivered=False, budget=299)
    assert item.price == D("291.91")


def test_screened_lows_preset_can_be_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    stamp = int(time())
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        cache(db, stamp)
        ((_, o),) = feed(db)
        t.record(db, "10316", o, "BrickDiscounts", CFG.zip_code, stamp)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=25).run()
    assert app.button(key="screened_lows").label == "Screened eBay lows (1)"
    app.button(key="screened_lows").click().run()
    assert not app.exception
    assert app.button(key="inspect_10316")
    assert app.checkbox(key="find_screened").value and app.checkbox(key="find_ebay_low").value
    assert app.selectbox(key="find_sort").value == "Below typical eBay price"
    assert set(app.pills(key="find_quick").value) == {"30%+ off", "201+ pieces"}
    app.button(key="clear_picks").click().run()
    assert not app.exception and not app.checkbox(key="find_screened").value
