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


def test_bookmark_exact_list_preserves_other_lists_and_goals(db):
    one = c.save_group(db, "For me")
    two = c.save_group(db, "Presents")
    t.save_watch(db, "10316", 330, 310)
    for gid in [one, two, one, None]:
        c.add_watch(db, "10316", gid)
    assert t.watchlist(db) == {"10316": 330}
    assert t.item_targets(db) == {"10316": 310}
    assert c.members(db, one) == c.members(db, two) == {"10316"}
    with pytest.raises(ValueError):
        c.add_watch(db, "10318", 999)
    assert "10318" not in t.watchlist(db)


def test_mix_interleaves_and_preserves_original_order_and_store_groups(db):
    (base,) = f.offers([entry(db)], NOW, CFG)

    def card(n):
        return [replace(base, item=t.catalog(db)[n])]

    first = card("10316")
    second = card("10318")
    third = card("75313")
    first.append(base)
    groups = [second, third, first]
    hints = {
        n: c.Suggestion(n, score, "reason", interest)
        for n, score, interest in [
            ("10316", 90, "Icons"),
            ("10318", 80, "Icons"),
            ("75313", 30, "Star Wars"),
        ]
    }
    assert f.personal_order(groups, hints, "Best mix") == [first, third, second]
    assert f.personal_order(groups, hints, "Most similar") == [first, second, third]
    assert f.personal_order(groups, hints, "Lowest price") == [second, third, first]
    assert len(first) == 2


def test_focus_on_pending_subject_keeps_all_possible_and_owned_sets_out(db):
    items = t.catalog(db)
    for n in ["10316", "10318", "10294"]:
        items[n] = items[n].model_copy(update={"name": "Ferrari " + n})
    c.save_owned(db, "10294")
    c.save_candidates(db, "My car", ["10316", "10318"])
    for focus in [["My car"], ["10294"], []]:
        assert [s.number for s in c.suggestions(db, items, seeds=focus)] == ["42143"]
    assert c.suggestions(db, items, exclude={"42143"}) == []


def test_personal_alert_preview_matches_notifications_and_scope(db):
    gid = c.save_group(db, "Next builds")
    cfg = Settings(zip_code="10001", alerts=AlertRules(recommended_only=True, group_id=gid))
    t.save_config(db, cfg)
    entries = [entry(db)]
    with db:
        t.record(db, "10316", entries[0][1], "Live", CFG.zip_code, NOW)
    assert not t.alert_preview(db, cfg, NOW)
    c.save_owned(db, "10318")
    assert not t.alert_preview(db, cfg, NOW)
    c.add_watch(db, "10316", gid)
    assert len(t.alert_preview(db, cfg, NOW)) == 1
    c.dismiss(db, "10316")
    assert not t.alert_preview(db, cfg, NOW)
    assert not t.notify(db, entries, t.watchlist(db), NOW)
    c.dismiss(db, "10316", False)
    assert len(t.notify(db, entries, t.watchlist(db), NOW)) == 1
    c.save_owned(db, "10316")
    assert not t.alert_preview(db, cfg, NOW)
    assert "Outside your recommendations" in t.personal_blockers(db, cfg.alerts)("10316")


def test_recommendation_grid_shares_baseline_and_watches(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "HOME", tmp_path)
    now = int(t.time())
    with closing(t.connect()) as db:
        t.save_config(db, CFG)
        gid = c.save_group(db, "Big sets")
        c.save_owned(db, "10318")
        initial = list(f.offers([entry(db)], NOW, CFG))
        f.start_visit(db, initial, now - 300)
        with db:
            offer = entry(db)[1].model_copy(
                update={"price": t.D(250), "url": "https://www.ebay.com/itm/123"}
            )
            t.record(db, "10316", offer, "Live", CFG.zip_code, now)
    app = AppTest.from_file(str(t.ROOT / "app.py"), default_timeout=20).run()
    app.sidebar.radio[0].set_value("For you").run()
    assert not app.exception and not app.button(key="rec_mark_seen").disabled
    app.segmented_control(key="rec_changes").set_value("Price drops").run()
    app.selectbox(key="rec_sort").set_value("Lowest price")
    app.selectbox(key="rec_destination").set_value(gid).run()
    app.button(key="rec_watch10316").click().run()
    assert not app.exception and app.button(key="rec_watch10316").disabled
    with closing(t.connect()) as db:
        assert c.members(db, gid) == {"10316"}
    app.button(key="rec_mark_seen").click().run()
    app.sidebar.radio[0].set_value("Deals").run()
    assert not app.exception and app.button(key="mark_seen").disabled


def test_batch_bookmarks_preserve_targets_and_rollback_new_lists(db):
    original = c.save_group(db, "Old")
    t.save_watch(db, "10316", 290, 255)
    c.add_watch(db, "10316", original)
    new = c.add_watches(db, ["10316", "10318", "10316"], new_name="Next")
    assert c.members(db, original) == {"10316"}
    assert c.members(db, new) == {"10316", "10318"}
    assert t.item_targets(db) == {"10316": 255}
    assert t.watchlist(db) == {"10316": 290, "10318": None}
    with pytest.raises(ValueError):
        c.add_watches(db, ["10294", "unknown"], new_name="Invalid")
    with pytest.raises(ValueError):
        c.add_watches(db, ["10294"], new_name="  NEXT  ")
    assert "10294" not in t.watchlist(db)
    assert c.groups(db) == {original: "Old", new: "Next"}
