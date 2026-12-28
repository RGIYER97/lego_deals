import csv
from contextlib import closing
from io import StringIO

import pytest
from streamlit.testing.v1 import AppTest

import finder as f
import tracker as t
from deals import D, Offer, evaluate

NOW = 1800000000
CFG = t.Settings(zip_code="10001")


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as conn:
        yield conn


def pick(db, price, number="10316", store="Target", **extra):
    item = t.catalog(db)[number]
    o = Offer(
        market=store,
        id=number,
        price=price,
        condition="Sealed",
        domestic=True,
        title=f"LEGO {number} {item.name} new sealed",
        **extra,
    )
    entry = (item, o, evaluate(item, o, CFG), None, "Live", NOW)
    return next(f.offers([entry], NOW, CFG))


def test_daily_history_uses_price_basis_condition_and_only_past_month(db):
    item = pick(db, 290, fees=15)
    delivered = pick(db, 290, shipping=20, fees=0)
    high = pick(db, 300, store="Amazon")
    for days, price in [(31, 140), (10, 360), (10, 295), (0, 290), (-1, 200)]:
        o = pick(db, price, shipping=15, fees=0).offer
        t.record(db, "10316", o, "Live", CFG.zip_code, NOW - days * t.DAY)
    db.execute(
        "INSERT INTO item_history VALUES(?,?,?,?,?)",
        ("different", "10316", "Complete used", NOW - 3 * t.DAY, "175"),
    )
    quotes = [item, delivered, high]
    f.attach_history(db, quotes, NOW)
    assert [p for _, p in item.daily_lows] == [295, 290]
    assert [p for _, p in delivered.daily_lows] == [310, 305]
    assert item.at_low and not high.at_low and not delivered.at_low
    filters = f.Filters(tracked_low=True)
    groups = f.shortlist(quotes, CFG, filters)
    assert groups == [[item]]
    assert f.comparison_groups(groups, quotes, CFG, filters, {}) == [[item, high]]


def test_repeated_checks_on_one_date_are_not_a_trend(db):
    m = pick(db, 275)
    for store, price in [("Target", 275), ("Amazon", 300)]:
        t.record(db, "10316", pick(db, price, store=store).offer, "Live", CFG.zip_code, NOW)
    f.attach_history(db, [m], NOW)
    assert len(m.daily_lows) == 1 and not m.at_low
    assert f.shortlist([m], CFG, f.Filters(tracked_low=True)) == []


def test_hide_until_comparable_price_drops_and_restore_survives_reopen(tmp_path):
    path = tmp_path / "state.sqlite"
    with closing(t.connect(path)) as db:
        m = pick(db, 290, shipping=10, fees=0)
        t.save_watch(db, "10316", 285, 260)
        f.hide_set(db, "10316", f.HIDE_OPTIONS[0], NOW, f.price_basis(m), m.price)
    with closing(t.connect(path)) as db:
        for quotes in [
            [],
            [pick(db, 250)],
            [pick(db, 280, shipping=20, fees=0)],
            [pick(db, 295, shipping=15, fees=0)],
        ]:
            assert "10316" in f.hidden_sets(db, quotes, NOW + 1)
        cheaper = pick(db, D("289.99"), store="Walmart", shipping=10, fees=0)
        assert not f.hidden_sets(db, [cheaper], NOW + 2)
        assert not f.hidden_sets(db, [m], NOW + 3)
        assert t.watchlist(db) == {"10316": 285} and t.item_targets(db) == {"10316": 260}


def test_week_and_permanent_hides(db):
    f.hide_set(db, "10316", f.HIDE_OPTIONS[1], NOW)
    f.hide_set(db, "10318", f.HIDE_OPTIONS[2], NOW)
    assert len(f.hidden_sets(db, [], NOW + 7 * t.DAY - 1)) == 2
    assert list(f.hidden_sets(db, [], NOW + 7 * t.DAY)) == ["10318"]
    f.restore_set(db, "10318")
    assert not f.hidden_sets(db, [], NOW + 999 * t.DAY)
    with pytest.raises(ValueError):
        f.hide_set(db, "10316", f.HIDE_OPTIONS[0], NOW)


def test_csv_uses_card_order_preserves_unknown_and_protects_formula_cells(db):
    a = pick(db, 305, seller="  =1+2")
    b = pick(db, 125, "10318", shipping=0, fees=5)
    a.item.name = '@Set, "Test"'
    payload = f.export_picks([[b], [a, pick(db, 350, store="Amazon")]], CFG, f.Visit(NOW, {}))
    rows = list(csv.DictReader(StringIO(payload.decode("utf-8-sig"))))
    assert [r["Set"] for r in rows] == ["10318", "10316"]
    assert rows[0]["Shipping USD"] == "0" and rows[0]["Delivered USD"] == "130"
    assert rows[1]["Shipping USD"] == rows[1]["Delivered USD"] == ""
    assert rows[1]["Name"] == "'" + a.item.name and rows[1]["Seller"] == "'=1+2"
    assert rows[1]["Since last visit"] == "New deal" and rows[1]["At tracked low"] == ""


def test_old_searches_default_to_all_history_and_new_filter_survives(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    with closing(t.connect()) as db:
        db.execute("""INSERT INTO saved_searches VALUES('Old', '{"sort":"Most saved"}')""")
        db.commit()
        assert not f.saved_searches(db)["Old"].tracked_low
        f.save_search(db, "Low", f.Filters(tracked_low=True))
        assert f.saved_searches(db)["Low"].tracked_low
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=25).run()
    app.toggle[0].set_value(True).run()
    app.checkbox(key="find_tracked_low").check().run()
    assert not app.exception and app.button(key="inspect_10316")
    assert not [b for b in app.button if (b.key or "").startswith("hide_pick_")]
