from contextlib import closing
from time import time

import pytest
from streamlit.testing.v1 import AppTest

import finder as f
import tracker as t
from deals import D, Offer, evaluate

CFG = t.Settings(zip_code="10001")
NOW = 1800000000


def offer(item, market, price, **changes):
    values = {
        "id": market,
        "market": market,
        "title": f"LEGO {item.number} {item.name} new sealed",
        "condition": "Sealed",
        "price": price,
    }
    o = Offer(**{**values, **changes})
    return item, o, evaluate(item, o, CFG), None, "Live", NOW


@pytest.fixture
def items():
    with closing(t.connect(":memory:")) as db:
        return t.catalog(db)


def test_compare_distinct_stores_before_filtering(items):
    a, b = items["10316"], items["10318"]
    entries = [
        offer(a, "Amazon", 275),
        offer(a, "Target", 290),
        offer(a, "Target", 300),
        offer(a, "Amazon", 277),
        offer(a, "Walmart", 270, shipping=9),
        offer(a, "LEGO", 260, condition="Unconfirmed new"),
        offer(a, "eBay", 220, feedback=5),
        offer(b, "LEGO", 100),
        offer(b, "Amazon", 130),
    ]
    quotes = list(f.offers(entries, NOW, CFG))
    assert (quotes[0].gap, quotes[0].other_store) == (15, "Target")
    assert quotes[1].gap == -15
    assert quotes[4].gap is None and quotes[5].gap is None
    results = f.shortlist(quotes, CFG, f.Filters(sort="Biggest store gap", min_gap=D("15")))
    assert [(group[0].item.number, group[0].gap) for group in results] == [
        ("10318", 30),
        ("10316", 15),
    ]
    result = f.shortlist(
        quotes, CFG, f.Filters(stores=("Amazon",), budget=D("280"), min_gap=D("10"))
    )
    assert len(result) == 1 and result[0][0].other_price == 290
    assert not f.shortlist(quotes, CFG, f.Filters(stores=("Target",), min_gap=D(0)))
    assert not f.shortlist(quotes, CFG, f.Filters(stores=("Walmart",), min_gap=D(0)))


def test_store_gap_uses_full_charges_and_ties(items):
    item = items["10316"]
    entries = [
        offer(item, "Target", 285, shipping=14, fees=1),
        offer(item, "Amazon", 300, shipping=0, fees=0),
        offer(item, "Walmart", 270),
    ]
    quotes = list(f.offers(entries, NOW, CFG))
    assert [m.gap for m in quotes] == [0, 0, None]
    assert not f.shortlist(quotes, CFG, f.Filters(min_gap=D("0.01")))
    assert len(f.shortlist(quotes, CFG, f.Filters(min_gap=D(0)))[0]) == 2


def test_checkout_estimate_never_makes_incomplete_offer_qualify(items):
    item = items["10316"]
    partial, complete = f.offers(
        [offer(item, "Target", 290, fees=5), offer(item, "Amazon", 300, shipping=10, fees=3)],
        NOW,
        CFG,
    )
    assert f.checkout_total(partial, None) is None
    assert f.checkout_total(partial, 0) == 295
    assert f.checkout_total(partial, 3.57) == D("298.57")
    assert f.checkout_total(complete, 25) == 313
    assert partial.offer.total is None and not partial.result.qualifies
    for invalid in [-1, 0.001, float("nan")]:
        with pytest.raises(ValueError):
            f.checkout_total(partial, invalid)


def test_saved_search_lifecycle(tmp_path):
    path = tmp_path / "deals.sqlite"
    filters = f.Filters(
        search="castle",
        themes=("Icons",),
        budget=D("119.99"),
        min_gap=D("4.50"),
        sort="Biggest store gap",
        watchlist=True,
    )
    with closing(t.connect(path)) as db:
        f.save_search(db, "  Weekend  ", filters)
        for name in ["weekend", " ", "x" * 61]:
            with pytest.raises(ValueError):
                f.save_search(db, name, f.Filters())
    with closing(t.connect(path)) as db:
        assert f.saved_searches(db) == {"Weekend": filters}
        f.save_search(db, "Weekend", f.Filters(), replace=True)
        assert f.saved_searches(db) == {"Weekend": f.Filters()}
        f.remove_search(db, "Weekend")
        assert not f.saved_searches(db)


def test_save_and_reopen_then_calculate(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        item = t.catalog(db)["10316"]
        for market, price in [("Target", 300), ("Amazon", 280)]:
            t.record(
                db, item.number, offer(item, market, price)[1], "Live", CFG.zip_code, int(time())
            )

    def dashboard():
        return AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()

    app = dashboard()
    app.selectbox(key="find_sort").set_value("Biggest store gap")
    app.text_input(key="find_query").set_value("Rivendell")
    app.number_input(key="find_budget").set_value(299.99)
    app.number_input(key="find_gap").set_value(15.5)
    app.multiselect(key="find_store").set_value(["Amazon"])
    app.multiselect(key="find_theme").set_value(["Icons"])
    next(i for i in app.text_input if i.label == "Name this search").set_value("My search")
    next(b for b in app.button if b.label == "Save current filters").click().run()
    assert not app.exception
    app = dashboard()
    app.button(key="load_search_My search").click().run()
    assert not app.exception
    assert app.text_input(key="find_query").value == "Rivendell"
    assert app.selectbox(key="find_sort").value == "Biggest store gap"
    assert app.number_input(key="find_gap").value == 15.5
    assert app.number_input(key="find_budget").value == 299.99
    assert app.multiselect(key="find_store").value == ["Amazon"]
    assert app.multiselect(key="find_theme").value == ["Icons"]
    app.button(key="inspect_10316").click().run()
    assert app.dataframe[0].value["Store"].tolist() == ["Amazon"]
    next(i for i in app.number_input if i.label == "Additional shipping and fees ($)").set_value(
        5.99
    ).run()
    assert not app.exception
    assert any("$285.99" in x.value for x in app.text)
    with closing(t.connect()) as db:
        assert all(entry[1].total is None for entry in t.listings(db, CFG))


def test_gap_keeps_comparison_and_watch_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        item = t.catalog(db)["10316"]
        for market, price in [("Target", 300), ("Amazon", 280), ("Walmart", 290)]:
            t.record(
                db, item.number, offer(item, market, price)[1], "Live", CFG.zip_code, int(time())
            )
        t.save_watch(db, item.number, 260, 255)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.number_input(key="find_gap").set_value(10.0)
    app.multiselect(key="find_store").set_value(["Amazon", "Walmart"]).run()
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    assert app.dataframe[0].value["Store"].tolist() == ["Amazon", "Walmart"]
    assert app.number_input(key="target10316").value == 260
    app.number_input(key="item_target10316").set_value(251.99)
    app.button(key="save_watch10316").click().run()
    assert not app.exception
    with closing(t.connect()) as db:
        assert t.watchlist(db)["10316"] == 260
        assert t.item_targets(db)["10316"] == D("251.99")
