from contextlib import closing
from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

import collection as c
import finder as f
import tracker as t
from deals import AlertRules, Offer, Settings, evaluate

NOW = 1800000000
CFG = Settings(zip_code="10001")


@pytest.fixture
def db():
    with closing(t.connect(":memory:")) as db:
        t.save_config(db, CFG)
        yield db


def test_import_variants_and_reimport(db):
    items = t.catalog(db)
    assert c.parse_import("10316, #10316-1; 21333\n10316-2", items) == (
        {"10316": 2, "21333": 1},
        ["10316-2"],
    )
    rows, skipped = c.parse_import(
        "\ufeffSet Number;NumberVariant;Qty Owned\n10316;1;2\n10316;1;1\n21333;1;0\n10294;1;-1\n00000;1;1",
        items,
    )
    assert rows == {"10316": 3} and skipped == ["10294-1", "00000-1"]
    c.save_owned(db, "10316", 1, True)
    c.save_owned(db, "21333")
    c.import_owned(db, rows)
    c.import_owned(db, rows)
    assert c.owned(db) == {"10316": (3, True), "21333": (1, False)}
    with pytest.raises(ValueError):
        c.import_owned(db, {"10316": 4, "00000": 1})
    assert c.owned(db)["10316"].quantity == 3
    c.remove_owned(db, "10316")
    assert list(c.owned(db)) == ["21333"]


def test_multiple_groups_keep_targets(db):
    one = c.save_group(db, "Cars")
    two = c.save_group(db, "Gifts")
    with pytest.raises(ValueError):
        c.save_group(db, " cars ")
    t.save_watch(db, "10316", 280, 250)
    c.set_members(db, one, ["10316", "21333"])
    c.assign(db, "10316", [one, two])
    assert c.members(db, one) == {"10316", "21333"}
    with pytest.raises(ValueError):
        c.set_members(db, one, ["00000"])
    assert c.members(db, one) == {"10316", "21333"}
    c.save_group(db, "Family", two)
    c.delete_group(db, one)
    assert c.members(db, two) == {"10316"} and c.groups(db) == {two: "Family"}
    assert t.watchlist(db) == {"10316": 280, "21333": None} and t.item_targets(db) == {"10316": 250}
    t.remove_watch(db, "10316")
    assert not c.members(db, two)
    assert c.save_group(db, "New") != one


def test_local_recommendations(db):
    items = t.catalog(db)

    def add(n, name, theme):
        items[n] = items["10316"].model_copy(update={"number": n, "name": name, "theme": theme})

    add("10328", "Bouquet of Roses", "Icons")
    add("10374", "Bouquet of Pink Roses", "Botanicals")
    add("72046", "Game Boy", "Super Mario")
    add("10306", "Atari 2600", "Icons")
    assert c.recommend(items, {}) == []
    normal = c.recommend(items, {"10328": c.Owner(1, False)})
    assert [s.number for s in normal] == ["10374"]
    c.dismiss(db, "10374")
    assert not c.recommend(items, {"10328": c.Owner(1, False)}, c.dismissed(db))
    c.dismiss(db, "10374", False)
    favorites = c.recommend(
        items, {"10328": c.Owner(1, True), "72046": c.Owner(2, False)}, c.dismissed(db)
    )
    assert favorites[0].score > normal[0].score and "Favorite" in favorites[0].reason
    assert favorites[1].number == "10306" and "retro gaming" in favorites[1].reason


def entry(db):
    item = t.catalog(db)["10316"]
    offer = Offer(
        id="1",
        title="LEGO Rivendell 10316 sealed",
        market="eBay",
        price=300,
        condition="Sealed",
        seller="Shop",
        positive=100,
        feedback=500,
        domestic=True,
        shipping=0,
        fees=0,
    )
    return (item, offer, evaluate(item, offer, CFG), None, "Live", NOW)


def test_filter_persistence_and_ownership(db):
    gid = c.save_group(db, "Later")
    c.set_members(db, gid, ["10316"])
    quotes = list(f.offers([entry(db)], NOW, CFG))
    c.annotate(db, quotes)
    filters = f.Filters(
        sort="Purchase confidence", group_id=gid, min_confidence=65, min_score=35, percent=30
    )
    f.set_default(db, filters)
    assert f.default_filters(db) == filters
    assert f.read_filters(b'{"sort":"True deal score"}').sort == "Deal quality"
    assert f.shortlist(quotes, CFG, filters)
    assert not f.shortlist(quotes, CFG, replace(filters, min_confidence=100))
    c.save_owned(db, "10316")
    c.annotate(db, quotes)
    assert not f.shortlist(quotes, CFG, filters)
    assert f.shortlist(quotes, CFG, replace(filters, hide_owned=False))
    c.delete_group(db, gid)
    c.annotate(db, quotes)
    assert not f.shortlist(quotes, CFG, replace(filters, hide_owned=False))


def test_alert_group_and_ownership(db):
    gid = c.save_group(db, "Home")
    cfg = Settings(zip_code="10001", alerts=AlertRules(group_id=gid))
    t.save_config(db, cfg)
    entries = [entry(db)]
    db.execute(
        "INSERT INTO offers VALUES('offer','10316','Live','10001',?,?)",
        (NOW, entries[0][1].model_dump_json()),
    )
    assert not t.alert_preview(db, cfg, NOW)
    assert not t.notify(db, entries, {}, NOW)
    c.set_members(db, gid, ["10316"])
    assert t.alert_preview(db, cfg, NOW)
    c.save_owned(db, "10316")
    assert not t.alert_preview(db, cfg, NOW)
    assert not t.notify(db, entries, t.watchlist(db), NOW)
    cfg.alerts.skip_owned = False
    t.save_config(db, cfg)
    assert t.alert_preview(db, cfg, NOW)
    assert len(t.notify(db, entries, t.watchlist(db), NOW)) == 1
    assert not t.notify(db, entries, t.watchlist(db), NOW)


def test_personal_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()

    def click(name):
        next(b for b in app.main.button if b.label == name).click().run()
        assert not app.exception

    app.sidebar.radio[0].set_value("For you").run()
    click("Add owned sets")
    app.selectbox(key="collection_set").set_value("10316").run()
    click("Add to collection")
    assert app.metric[0].value == "1"
    click("Find sets for me")
    next(b for b in app.selectbox if b.label == "Show").set_value("Full catalog").run()
    assert "10316" not in app.dataframe[0].value["Set"].str[:5].tolist()
    click("Not for me")
    click("Restore suggestion")
    app.sidebar.radio[0].set_value("Watchlist").run()
    app.text_input[0].set_value("Big builds")
    click("Create list")
    app.multiselect[0].set_value(["10316", "10294"]).run()
    click("Save list members")
    with closing(t.connect()) as db:
        assert c.members(db, 1) == {"10316", "10294"}
    app.sidebar.radio[0].set_value("Alerts").run()
    app.selectbox(key="alert_group").set_value(1)
    click("Save alert rules")
    with closing(t.connect()) as db:
        assert t.settings(db).alerts.group_id == 1


def test_ambiguous_names_cannot_suppress_alerts_or_fake_ownership(db):
    items = t.catalog(db)
    for n in ["10316", "10318"]:
        items[n] = items[n].model_copy(update={"name": "Ferrari " + n})
    c.save_candidates(db, "Ferrari", ["10316", "10318"])
    assert c.owned(db) == {}
    suggestions = c.recommend(items, {}, pending_sets=c.pending(db))
    assert [s.number for s in suggestions] == ["42143"]
    assert "pending" in suggestions[0].reason
    assert t.alert_scope(db, [entry(db)], AlertRules())
    c.save_owned(db, "10316")
    assert not c.pending(db) and list(c.owned(db)) == ["10316"]


def test_price_and_seller_evidence_are_independent(db):
    item, offer, r, *_ = entry(db)
    unknown = evaluate(item, offer.model_copy(update={"feedback": None, "seller": ""}), CFG)
    risky = evaluate(item, offer.model_copy(update={"positive": t.D(80)}), CFG)
    assert r.score == unknown.score == risky.score
    assert risky.confidence_score <= 25 and unknown.confidence_score <= 49 < r.confidence_score
    assert r.score == 80
    assert evaluate(item, offer.model_copy(update={"shipping": t.D(50)}), CFG).score < r.score
