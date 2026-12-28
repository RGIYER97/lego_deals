from contextlib import closing

import pytest
from streamlit.testing.v1 import AppTest

import finder as f
import tracker as t
from deals import D, Offer, evaluate

NOW = 1800000000
CFG = t.Settings(zip_code="10001")


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        yield db


def entry(item, market, price, stamp=NOW, **changes):
    fields = {
        "market": market,
        "id": market,
        "title": f"LEGO {item.number} {item.name} new sealed",
        "seller": "Shop",
        "feedback": 200,
        "positive": 99.9,
        "condition": "Sealed",
        "domestic": True,
        "price": price,
    }
    o = Offer(**{**fields, **changes})
    return item, o, evaluate(item, o, CFG), None, "Live", stamp


def shortlist(entries, **filters):
    return f.shortlist(f.offers(entries, NOW, CFG), CFG, f.Filters(**filters))


def test_known_cost_and_budget_apply_before_grouping(db):
    item = t.catalog(db)["10316"]
    quotes = [
        entry(item, "Target", 250, shipping=55),
        entry(item, "Walmart", 295, shipping=0, fees=1),
        entry(item, "Walmart", 290, shipping=20, fees=0),
        entry(item, "Amazon", 280, fees=15),
        entry(item, "eBay", 350, shipping=150, fees=0),
    ]
    (group,) = shortlist(quotes)
    assert [(m.offer.market, m.price) for m in group] == [
        ("Walmart", 296),
        ("Amazon", 295),
        ("Target", 305),
    ]
    assert group[0].result.qualifies
    assert shortlist(quotes, sort="Lowest price")[0][0].offer.market == "Amazon"
    assert not shortlist(quotes, budget=D(294))
    assert not shortlist(quotes, stores=("Target",), percent=40)
    assert not shortlist(quotes, stores=("Amazon",), delivered=True)
    assert [m.price for m in shortlist(quotes, delivered=True)[0]] == [296]


def test_trust_filters_and_stale_quotes(db):
    item = t.catalog(db)["10316"]
    quotes = [
        entry(item, "eBay", 50, NOW - 6 * t.HOUR),
        entry(item, "Target", 210, feedback=80),
        entry(item, "Walmart", 175, positive=98.9),
        entry(item, "Brick Owl", 230, feedback_count=1500, feedback=None),
        entry(item, "Amazon", 310),
        entry(item, "LEGO", 120, active=False),
    ]
    assert not shortlist([entry(item, "eBay", 200, concerns=["Authenticity complaints (1)"])])
    assert not shortlist([entry(item, "eBay", 200, protected=False)])
    assert not shortlist([entry(item, "eBay", 140)])
    assert shortlist(quotes, trusted=True)[0][0].price == 310
    assert len(shortlist(quotes)[0]) == 2
    assert not shortlist(quotes, trusted=True, delivered=True)
    assert not shortlist(quotes, watchlist=True)
    assert not shortlist(
        [entry(item.model_copy(update={"verified": False}), "eBay", 150)], verified=True
    )
    assert not shortlist(
        [
            entry(
                item,
                "eBay",
                150,
                condition="Complete used",
                title="LEGO 10316 Rivendell complete used",
            )
        ]
    )


def test_search_sort_and_watchlist(db):
    items = t.catalog(db)
    quotes = [entry(items["10316"], "Target", 310), entry(items["10318"], "LEGO", 130)]
    assert shortlist(quotes, search="icons #10316 Rivendell")[0][0].price == 310
    assert not shortlist(quotes, search="Icons Castle")
    assert not shortlist(quotes, themes=("Space",))
    assert not shortlist(quotes, savings=200)
    assert not shortlist(quotes, pieces=7000)
    assert not shortlist(quotes, thresholds=True, budget=D(129))
    assert shortlist(quotes, sort="Most saved")[0][0].item.number == "10316"
    assert shortlist(quotes, sort="Lowest price")[0][0].item.number == "10318"
    result = f.shortlist(
        f.offers(quotes, NOW, CFG), CFG, f.Filters(watchlist=True), {"10318": None}
    )
    assert len(result) == 1 and result[0][0].item.number == "10318"


def test_prior_lows_exclude_old_and_current_quotes_and_separate_bases(db):
    item = t.catalog(db)["10316"]
    for days, price in [(40, 100), (5, 305), (1, 320), (0, 200)]:
        _, o, *_ = entry(item, "Target", price, shipping=20, fees=2)
        t.record(db, item.number, o, "Live", CFG.zip_code, NOW - days * t.DAY)
    group = shortlist([entry(item, "Target", 200, shipping=20, fees=2), entry(item, "eBay", 201)])[
        0
    ]
    assert f.previous_lows(db, group) == {"Target": 327, "eBay": 305}


def test_finder_ui_filters_and_dialog(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.toggle[0].set_value(True).run()
    app.text_input(key="find_query").set_value("10316").run()
    assert not app.exception
    assert [b.key for b in app.main.button if (b.key or "").startswith("inspect_")] == [
        "inspect_10316"
    ]
    app.number_input(key="find_budget").set_value(310).run()
    assert not app.exception and app.info
    app.button(key="clear_picks").click().run()
    assert (
        not app.exception
        and len([b for b in app.main.button if (b.key or "").startswith("inspect_")]) == 7
    )
    app.button(key="inspect_10316").click().run()
    assert not app.exception
    assert app.dataframe[0].value["Known cost"].tolist() == [324]


def test_top_picks_scrolls_through_every_match(tmp_path, monkeypatch):
    from time import time

    monkeypatch.setattr(t, "HOME", tmp_path)
    numbers = [str(90000 + i) for i in range(14)]
    with closing(t.connect()) as db, db:
        t.save_config(db, CFG)
        template = t.catalog(db)["10316"]
        for i, number in enumerate(numbers):
            item = template.model_copy(update={"number": number})
            t.save_item(db, item)
            offer = entry(item, "Target", 250 + i, shipping=0, fees=0)[1]
            offer.id = number
            t.record(db, number, offer, "Live", CFG.zip_code, int(time()))

    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    assert not app.exception
    assert not any(box.label == "Page" for box in app.selectbox)
    assert [b.key for b in app.main.button if (b.key or "").startswith("inspect_")] == [
        "inspect_" + number for number in numbers
    ]
    app.button(key="inspect_90013").click().run()
    assert not app.exception and app.dataframe[0].value["Known cost"].tolist() == [263]


def test_visits_compare_store_lows_and_ignore_timestamp_only_updates(db):
    a, b = (t.catalog(db)[n] for n in ["10316", "10318"])
    initial = [
        entry(a, "Target", 310, shipping=20, fees=0),
        entry(a, "Target", 320, shipping=5, fees=0),
        entry(a, "LEGO", 285),
    ]
    first = f.start_visit(db, list(f.offers(initial, NOW, CFG)), NOW)
    assert [first.change(m) for m in f.offers(initial, NOW, CFG)] == ["", "", ""]
    current = [
        entry(a, "Target", 300, shipping=15, fees=0),
        entry(a, "LEGO", 285, stamp=NOW + 30),
        entry(a, "Walmart", 340),
        entry(b, "Amazon", 120),
    ]
    quotes = list(f.offers(current, NOW + 60, CFG))
    visit = f.start_visit(db, quotes, NOW + 60)
    assert visit.stamp == NOW
    assert [visit.change(m) for m in quotes] == ["Down $10.00", "", "New store", "New deal"]
    rank = f.ranking(CFG, "Lowest price")
    groups = f.shortlist(quotes, CFG, f.Filters(sort="Lowest price"))
    new, drops = f.changes_since(groups, visit, rank)
    assert [g[0].offer.market for g in new] == ["Amazon", "Walmart"]
    assert len(new[1]) == 3 and len(drops) == 1 and drops[0][0].offer.market == "Target"
    assert f.changes_since(f.shortlist(quotes, CFG, f.Filters(stores=("LEGO",))), visit, rank) == (
        [],
        [],
    )
    f.start_visit(db, [], NOW + 70)
    next_visit = f.start_visit(db, quotes, NOW + 80)
    assert next_visit.stamp == NOW + 60
    assert f.changes_since(groups, next_visit, rank) == ([], [])


def test_visits_require_matching_charges_and_condition(db):
    item = t.catalog(db)["10316"]
    initial = [entry(item, "Target", 300, shipping=10, fees=0)]
    visit = f.start_visit(db, list(f.offers(initial, NOW, CFG)), NOW)
    current = [
        entry(item, "Target", 270),
        entry(item, "Target", 300, shipping=10),
        entry(item, "Target", 295, shipping=20, fees=0),
        entry(item, "Target", 270, shipping=5, fees=0, condition="Unconfirmed new"),
    ]
    assert [visit.change(m) for m in f.offers(current, NOW, CFG)] == [""] * 4


def test_visit_snapshot_persists_across_browser_sessions(tmp_path, monkeypatch):
    from time import time

    monkeypatch.setattr(t, "HOME", tmp_path)

    def record(number, price):
        with closing(t.connect()) as db, db:
            t.save_config(db, CFG)
            item = t.catalog(db)[number]
            offer = entry(item, "Target", price, shipping=0, fees=0)[1]
            offer.id = number
            t.record(db, number, offer, "Live", CFG.zip_code, int(time()))

    def open_dashboard():
        return AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()

    def matches(app):
        assert not app.exception
        return [b.key for b in app.main.button if (b.key or "").startswith("inspect_")]

    record("10316", 300)
    first = open_dashboard()
    assert matches(first) == ["inspect_10316"] and first.button(key="mark_seen").disabled
    record("10316", 275)
    record("10318", 120)
    app = open_dashboard()
    assert not app.button(key="mark_seen").disabled
    app.segmented_control(key="find_changes").set_value("New since last visit").run()
    assert matches(app) == ["inspect_10318"]
    app.text_input(key="find_query").set_value("Icons").run()
    assert matches(app) == ["inspect_10318"]
    app.segmented_control(key="find_changes").set_value("Price drops").run()
    assert matches(app) == ["inspect_10316"]
    app.button(key="mark_seen").click().run()
    assert not app.exception and app.button(key="mark_seen").disabled
    assert len(matches(app)) == 2
    assert open_dashboard().button(key="mark_seen").disabled
