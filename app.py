"""Local dashboard for LEGO Deal Finder."""

import csv
import re
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
from io import StringIO
from time import time

import httpx
import plotly.graph_objects as go
import streamlit as st
from pydantic import ValidationError

import schedule
import sources
import tracker as t
from deals import BANDS, SCORE_WEIGHTS, Offer, Set, Settings, Tier, complaints
from sample import preview

st.set_page_config(page_title="LEGO Deal Finder", page_icon="🧱", layout="wide")
st.markdown(
    """<style>
.block-container{max-width:1370px;padding-top:3.6rem}
h1,h2,h3{letter-spacing:-.035em}
[data-testid="stMetric"]{background:#113348;color:#fff;padding:16px 20px;border-radius:14px;border-bottom:4px solid #efbd4b}
[data-testid="stMetricLabel"] p{color:#c7e3df}
[data-testid="stMetricValue"], [data-testid="stMetricValue"] *{color:#ffffff!important;font-size:1.85rem;font-weight:600}
[data-testid="stVerticalBlockBorderWrapper"]{background:white}
[data-testid="stSidebar"]{background:#edf2f0}
</style>""",
    unsafe_allow_html=True,
)


def money(x):
    return "Unknown" if x is None else f"${x:,.2f}"


def label(items, n):
    return f"{n} · {items[n].name}"


def search_links(item, prefix="", condition="Unknown"):
    prefix += item.number
    code = item.code
    cols = st.columns(4)
    cols[0].link_button(
        "Search eBay",
        f"https://www.ebay.com/sch/i.html?_nkw=LEGO+{code}&LH_BIN=1&_sop=15",
        key=prefix + "eb",
    )
    cols[1].link_button(
        "Search Brick Owl",
        f"https://www.brickowl.com/search/catalog?query={item.variant}&cat=3&utm_source=legodealfinder",
        key=prefix + "bo",
    )
    cols[2].link_button(
        "BrickLink guide",
        f"https://www.bricklink.com/v2/catalog/catalogitem.page?S={item.variant}#T=P",
        key=prefix + "bl",
    )
    cols[3].link_button("eBay sold", sources.sold_url(item, condition), key=prefix + "sold")


def retailer_links(item):
    code = item.code
    return {
        "Amazon": f"https://www.amazon.com/s?k=lego+{code}",
        "Walmart": f"https://www.walmart.com/search?q=lego+{code}",
        "Target": f"https://www.target.com/s?searchTerm=lego+{code}",
        "LEGO": f"https://www.lego.com/en-us/search?q={code}",
    }


def comparison_links(item):
    code = item.code
    with st.expander("Compare other stores, local listings and auctions"):
        st.caption(
            "Open a search to verify stock and delivered prices. For an auction, subtract shipping and fees from your delivered target to find your maximum bid."
        )
        links = {
            **retailer_links(item),
            "Mercari": f"https://www.mercari.com/search/?keyword=lego%20{code}",
            "Facebook Marketplace": f"https://www.facebook.com/marketplace/search/?query=lego%20{code}",
            "eBay auctions": f"https://www.ebay.com/sch/i.html?_nkw=LEGO+{code}&LH_Auction=1&_sop=1",
        }
        st.markdown(" · ".join(f"[{k}]({v})" for k, v in links.items()))


def show_result(item, o, r, b, origin, seen):
    prefix = t.key_for(o, origin)
    with st.container(border=True):
        l, m, right = st.columns([3, 1.5, 1.5])
        with l:
            feed_price = origin == "Live" and o.market == "Amazon"
            condition = "Confirm condition" if feed_price else o.condition
            st.caption(
                f"{item.theme.upper()}   /   {item.number}   ·   {o.market}   ·   {condition}"
            )
            st.subheader(item.name)
            st.text("Advertised by Brickset Bargain Watch" if feed_price else o.title)
            a, bcol = st.columns(2)
            a.button(
                "Compare stores",
                key=prefix + "compare",
                on_click=open_comparison,
                args=(item.number,),
            )
            bcol.link_button(
                "eBay sold prices", sources.sold_url(item, o.condition), key=prefix + "sales"
            )
        with m:
            if o.total is None:
                st.caption("Item price")
                st.subheader(money(o.price))
                st.caption("Confirm shipping and fees at checkout")
            else:
                st.caption("Delivered · pre-tax")
                st.subheader(money(o.total))
                st.caption(
                    f"{money(o.price)} + {money(o.shipping)} shipping + {money(o.fees)} fees"
                )
        with right:
            st.caption(r.grade)
            st.write(f"**{r.score}/100** · {r.confidence} confidence")
            if r.discount is not None:
                st.subheader(f"{r.discount:.1f}% off")
            basis = "MSRP" if item.verified else "US retail · verify launch"
            savings = f"  ·  Save {money(r.saved)}" if r.saved is not None else ""
            st.caption(f"{basis} {money(item.msrp)}{savings}")
            if o.url:
                st.link_button(
                    "View listing ↗" if o.market != "Brick Owl" else "View Brick Owl ↗",
                    o.url,
                    key=prefix + "link",
                    type="primary",
                )
        if r.reasons:
            st.warning(" • ".join(r.reasons))
        rating = f"{o.positive}% positive" if o.positive is not None else "Rating unknown"
        review_label = (
            "User assessment"
            if origin == "Manual"
            else f"{o.comments_checked if o.comments_checked is not None else 'No'} reviews checked"
        )
        st.caption(
            f"{origin} · {t.when(seen)}   |   {o.seller or 'Seller unknown'} · {rating} · feedback score {o.feedback if o.feedback is not None else 'unknown'}   |   {review_label}"
        )
        with st.expander("Deal score, price comparison and seller checks"):
            st.write(
                " · ".join(
                    f"{label} {r.points[label]}/{weight}"
                    if r.points[label] is not None
                    else f"{label} unavailable"
                    for label, weight in SCORE_WEIGHTS.items()
                )
            )
            st.caption(
                "Missing factors earn zero points. Prices exclude unknown charges. Review flags lower confidence."
            )
            if o.image and re.match(r"https://(?:[\w-]+\.)*ebayimg\.com/", o.image):
                st.image(o.image, width=185)
            if b:
                st.write(
                    f"BrickLink US stores • {b.count} single-unit sales • six-month item median {money(b.median)}"
                )
                if r.market_discount is not None:
                    st.write(
                        f"Delivered price vs item median: {r.market_discount:.1f}% below (negative means higher)."
                    )
                elif b.count < 10:
                    st.write("Fewer than 10 sales. History excluded from ranking.")
            else:
                st.write("No current sales benchmark.")
            st.caption(
                f"Price per piece: {money(o.total / item.pieces) if o.total is not None else 'Unknown'} • {item.pieces:,} pieces"
            )
            st.caption(
                "BrickLink new and used grades are approximate comparisons. Historical figures exclude shipping. Review completeness, seller terms and checkout totals before purchasing."
            )
            st.write(
                "Buyer protection: "
                + {None: "Check marketplace terms", False: "Unavailable", True: "Indicated"}[
                    o.protected
                ]
            )
            if item.estimate:
                st.write("BrickEconomy new estimate", money(item.estimate))
            if item.source.startswith("https://"):
                st.link_button("MSRP reference", item.source, key=prefix + "msrp")
            search_links(item, prefix, o.condition)


def dashboard(items, cfg, entries, watched, demo):
    good = [e for e in entries if e[2].qualifies]
    c = st.columns(3)
    c[0].metric("Sets in catalog", len(items))
    c[1].metric("Qualifying listings", len(good))
    c[2].metric(
        "Best delivered discount", f"{max(x[2].discount for x in good):.1f}%" if good else "—"
    )
    if not entries and not demo:
        st.subheader("Start with a set")
        st.write(
            "Pick a set and check current listings. Enter your quote in Check a listing, or connect APIs in Settings. Explore demo shows a sample comparison."
        )
        n = st.selectbox(
            "Set catalog",
            list(items),
            format_func=lambda x: label(items, x),
            index=list(items).index("10316") if "10316" in items else 0,
        )
        item = items[n]
        ceiling = cfg.ceiling(item.msrp)
        if ceiling > 0:
            st.write(
                f"US retail {money(item.msrp)} · aim for **{money(ceiling)} or less** including shipping and fees."
            )
        else:
            st.warning(
                "The required savings exceed this set's retail price. Adjust the thresholds in Settings."
            )
        search_links(item)
        comparison_links(item)
        st.divider()
        st.subheader("Delivered price targets")
        st.caption(
            "Maximum prices that meet both of your discount thresholds, before seller and history checks."
        )
        st.dataframe(
            [
                {
                    "Set": i.number,
                    "Name": i.name,
                    "Theme": i.theme,
                    "US retail": money(i.msrp),
                    "Target": money(cfg.ceiling(i.msrp)) if cfg.ceiling(i.msrp) > 0 else "—",
                    "Launch verified": i.verified,
                }
                for i in items.values()
            ],
            hide_index=True,
        )
        return
    view = (
        st.segmented_control(
            "Results",
            ["Best deals", "Review queue", "All listings"],
            default="Best deals" if good else "All listings",
            label_visibility="collapsed",
        )
        or "Best deals"
    )
    with st.expander("Filter by price, theme, condition and seller"):
        l, m, r = st.columns(3)
        with l:
            themes = st.multiselect("Theme", sorted({x.theme for x in items.values()}))
            price = st.number_input("Delivered price ceiling ($)", 0.0, value=None)
            ship = st.checkbox("Free shipping only")
            watch = st.checkbox("Watchlist only")
            life = st.selectbox("Retail status", ["All", "Retired", "Current"])
        with m:
            market = st.multiselect("Marketplace", sorted({entry[1].market for entry in entries}))
            cond = st.multiselect("Condition", ["Sealed", "Complete used", "Unknown"])
            off = st.number_input("Minimum discount (%)", 0, 100, value=0)
            save = st.number_input("Minimum savings ($)", 0, value=0)
            feedback = st.number_input("Minimum feedback score", 0, value=0)
        with r:
            minprice = st.number_input("Minimum MSRP ($)", 0, value=0)
            maxprice = st.number_input("Maximum MSRP ($)", 0, value=None)
            pieces = st.number_input("Minimum pieces", 0, value=0)
            year = st.number_input("Release year", 1949, 2100, value=None)
    left, right = st.columns([2, 1])
    query = left.text_input("Search by set name or number", placeholder="Try 10316 or Rivendell")
    orders = {
        "Deal quality": None,
        "Highest deal score": lambda e: -e[2].score,
        "Lowest item price": lambda e: e[1].price,
        "Lowest delivered": lambda e: e[1].total or D("Infinity"),
        "Biggest discount": lambda e: -(e[2].discount if e[2].discount is not None else -9999),
        "Dollars saved": lambda e: -(e[2].saved if e[2].saved is not None else -999999),
        "Below market": lambda e: (
            -(e[2].market_discount if e[2].market_discount is not None else -9999)
        ),
        "Newest check": lambda e: -e[5],
        "Price per piece": lambda e: (e[1].total or D("Infinity")) / e[0].pieces,
        "Theme": lambda e: e[0].theme.casefold(),
        "Most pieces": lambda e: -e[0].pieces,
        "Newest release": lambda e: -e[0].year,
        "Recommended age": lambda e: e[0].min_age or float("inf"),
    }
    sort = right.selectbox("Sort by", list(orders))
    shown = []
    for e in entries:
        i, o, r, *_ = e
        if (
            view == "Best deals"
            and not r.qualifies
            or view == "Review queue"
            and r.grade != "Review"
        ):
            continue
        if (
            themes
            and i.theme not in themes
            or market
            and o.market not in market
            or cond
            and o.condition not in cond
        ):
            continue
        if price is not None and (o.total is None or o.total > D(str(price))):
            continue
        if (
            off
            and (r.discount is None or r.discount < off)
            or save
            and (r.saved is None or r.saved < save)
        ):
            continue
        if ship and o.shipping != 0 or watch and i.number not in watched:
            continue
        if life != "All" and i.retired != (life == "Retired"):
            continue
        if (
            i.msrp < minprice
            or maxprice is not None
            and i.msrp > maxprice
            or (o.feedback or 0) < feedback
            or i.pieces < pieces
            or year
            and i.year != year
        ):
            continue
        if query.lower() not in label(items, i.number).lower():
            continue
        shown.append(e)
    if orders[sort]:
        shown.sort(key=orders[sort])
    if not shown:
        st.info(
            "No listings match this view. Use Check a listing to price a quote, or connect a marketplace in Settings and refresh."
        )
    else:
        st.caption(
            f"{len(shown)} listings · USD before sales tax · delivery ZIP {cfg.zip_code or 'unset'}"
        )
        page = st.number_input("Page", 1, (len(shown) + 11) // 12) if len(shown) > 12 else 1
        for e in shown[12 * (page - 1) : 12 * page]:
            show_result(*e)


def explore(db, items, cfg, demo):
    basis = st.radio(
        "Compare against US retail", ["Item price", "Delivered total"], horizontal=True
    )
    delivered = basis == "Delivered total"
    if delivered:
        st.caption(
            "Includes known shipping and mandatory fees before tax. Quotes with missing charges are excluded."
        )
    else:
        st.caption(
            "Savings exclude shipping and fees. Choose Delivered total to require a complete quote."
        )
    theme, price, pct, minimum = st.columns([2, 1, 1, 1])
    themes = theme.multiselect("Theme", sorted({i.theme for i in items.values()}))
    budget = price.number_input("Max price ($)", 0.01, value=None)
    percent = pct.number_input("Minimum off (%)", 0, 100, value=0)
    pieces = minimum.number_input("Min pieces", 0, value=0)
    with st.expander("More filters"):
        a, b, c = st.columns(3)
        years = a.multiselect(
            "Release year", sorted({i.year for i in items.values()}, reverse=True)
        )
        max_pieces = a.number_input("Max pieces", 1, value=None)
        age = a.number_input("Builder age", 1, 99, value=None)
        markets = b.multiselect(
            "Store",
            ["Amazon", "Walmart", "Target", "LEGO", "Brick Owl", "eBay", "BrickLink", "Other"],
        )
        conditions = b.multiselect(
            "Condition",
            ["Sealed", "Unconfirmed new", "Complete used"],
            default=["Sealed", "Unconfirmed new"],
        )
        saved = b.number_input("Minimum savings ($)", 0, value=0)
        score = c.number_input("Minimum deal score", 0, 100, value=0)
        verified = c.checkbox("Verified launch MSRP only")
        free = c.checkbox("Free shipping only")
        qualified = c.checkbox("Meets my deal settings")
    candidates = {
        i.number
        for i in items.values()
        if (not themes or i.theme in themes)
        and (not years or i.year in years)
        and i.pieces >= pieces
        and (max_pieces is None or i.pieces <= max_pieces)
        and (age is None or i.min_age is not None and i.min_age <= age)
        and (not verified or i.verified)
    }
    now = int(time())
    entries = t.listings(db, cfg, now)
    quoted = {
        item.number for item, *_ in t.current_quotes(entries, now) if item.number in candidates
    }
    if not demo:
        checks = dict(db.execute("SELECT number,seen FROM checked_sets"))
        pending = sorted(
            (n for n in candidates if n not in quoted and checks.get(n, 0) < now - 5 * t.HOUR),
            key=lambda n: (checks.get(n, 0), -items[n].year, n),
        )[:10]
        can_scan = sources.ready("Brick Owl") or (
            sources.ready("eBay") and not sources.ebay_sandbox()
        )
        if (
            pending
            and can_scan
            and st.button(f"Check {len(pending)} more matching sets", disabled=not cfg.zip_code)
        ):
            with st.spinner("Checking new sets against your filters…"):
                schedule.refresh(db, pending)
            st.rerun()
    matches = t.discounts(
        entries,
        candidates,
        now,
        delivered=delivered,
        percent=percent,
        budget=D(str(budget)) if budget is not None else None,
        savings=saved,
        markets=markets,
        conditions=conditions,
        free_shipping=free,
        qualified=qualified,
        min_score=score,
    )
    st.write(
        f"**{len(matches):,} sets below retail** · {len(quoted):,} with recent quotes across {len(candidates):,} catalog matches"
    )
    if not matches:
        st.info("No current offers meet these filters. Try a lower discount or check more sets.")
        return
    st.caption(
        "Cheapest matching offer per set. Click column headers to sort. A reference marked Verify is a catalog price awaiting launch MSRP confirmation."
    )
    rows = [
        {
            "Set": m.item.number,
            "Name": m.item.name,
            "Theme": m.item.theme,
            basis: float(m.price),
            "Off": float(m.percent),
            "Save": float(m.saved),
            "US retail": float(m.item.msrp),
            "MSRP": "Verified" if m.item.verified else "Verify",
            "Store": m.offer.market,
            "Offer": m.offer.url or None,
            "Pieces": m.item.pieces,
            "Year": m.item.year,
            "Age": m.item.min_age,
            "Condition": t.advertised_condition(m.offer, m.origin),
            "Score": m.result.score,
            "Confidence": m.result.confidence,
            "Status": m.result.grade,
            "Source": m.origin,
            "As of": t.when(m.seen),
        }
        for m in matches
    ]
    st.dataframe(
        rows,
        hide_index=True,
        width="stretch",
        column_config={
            **{
                name: st.column_config.NumberColumn(format="$%.2f")
                for name in (basis, "Save", "US retail")
            },
            "Off": st.column_config.NumberColumn(format="%.1f%%"),
            "Offer": st.column_config.LinkColumn(display_text="Open"),
        },
    )
    n = st.selectbox(
        "Inspect a match", [m.item.number for m in matches], format_func=lambda x: label(items, x)
    )
    match = next(m for m in matches if m.item.number == n)
    if match.result.reasons:
        st.caption(" · ".join(match.result.reasons))
    st.button("Compare stores", on_click=open_comparison, args=(n,))
    if not demo:
        watch_editor(db, n, t.watchlist(db).get(n), t.item_targets(db).get(n))


def checker(db, items, cfg):
    st.write(
        "Paste a listing link and enter the quoted amounts for your ZIP. Leave unknown costs blank. Enter zero for confirmed free shipping or no fees."
    )
    n = st.selectbox("Set", list(items), format_func=lambda x: label(items, x))
    item = items[n]
    search_links(item)
    comparison_links(item)
    with st.form("quote-" + n):
        title = st.text_input("Listing title exactly as advertised")
        url = st.text_input("Listing URL (https://)")
        a, b, c = st.columns(3)
        market = a.selectbox(
            "Marketplace", ["eBay", "Brick Owl", "BrickLink", *retailer_links(item), "Other"]
        )
        condition = b.selectbox("Advertised condition", ["Sealed", "Complete used", "Unknown"])
        seller = c.text_input("Seller name")
        price = a.number_input("Price ($)", 0.01, value=None)
        shipping = b.number_input("Shipping ($)", 0.0, value=None)
        fees = c.number_input("Mandatory fees ($)", 0.0, value=None)
        positive = a.number_input("Positive feedback (%)", 0.0, 100.0, value=None)
        score = b.number_input("Feedback score", 0, value=None)
        protection = c.selectbox("Buyer protection", ["Unknown", "Yes", "No"])
        domestic = st.checkbox(f"US seller ships to {cfg.zip_code or 'my US ZIP'} at this price")
        fixed = st.checkbox("Available now at a fixed price")
        checked = st.checkbox("I checked the listing description and recent seller reviews")
        negative = st.text_area("Optional negative or neutral reviews, one per line")
        if st.form_submit_button("Evaluate and save quote", type="primary"):
            if not cfg.zip_code or not url:
                st.error("Save your ZIP in Settings and provide a link first.")
                return
            comments = [
                {"commentType": "NEGATIVE", "feedbackComment": {"commentText": v}}
                for v in negative.splitlines()
                if v.strip()
            ]
            flags = complaints(comments)
            if not checked:
                flags.append("Check seller comments and description")
            try:
                offer = Offer(
                    id=t.manual_id(market, url),
                    market=market,
                    title=title,
                    url=url,
                    condition=condition,
                    seller=seller,
                    price=price,
                    shipping=shipping,
                    fees=fees,
                    positive=positive,
                    feedback=score,
                    domestic=domestic,
                    fixed=fixed,
                    protected={"Unknown": None, "Yes": True, "No": False}[protection],
                    concerns=flags,
                )
            except ValidationError:
                st.error("Check the title, URL, price and cents.")
                return
            now = int(time())
            with db:
                t.record(db, n, offer, "Manual", cfg.zip_code, now)
            result = next(
                r
                for _, o, r, _, origin, _ in t.listings(db, cfg, now)
                if origin == "Manual" and o.id == offer.id and o.market == offer.market
            )
            st.success(
                f"{result.grade} · {money(offer.total)} delivered · savings {money(result.saved)} · "
                f"{result.score}/100 · {result.confidence} confidence"
            )
            if result.reasons:
                st.warning(" • ".join(result.reasons))
    st.caption("Manual quotes need checking after 24 hours. Re-enter a URL to replace its quote.")
    for key, doc in db.execute("SELECT key,doc FROM offers WHERE origin='Manual'"):
        o = Offer.model_validate_json(doc)
        if st.button(f"Remove · {o.title} · {money(o.total)}", key=key):
            with db:
                db.execute("DELETE FROM offers WHERE key=?", (key,))
            st.rerun()


def import_brickset(db, years, theme=""):
    releases = []
    progress = st.progress(0)
    try:
        with httpx.Client(
            timeout=35, headers={"User-Agent": "PersonalLEGODealFinder/1.0"}
        ) as client:
            for index, year in enumerate(years):
                progress.progress(index / len(years), text=f"Reading {year} releases…")
                if theme:
                    releases.extend(sources.brickset(client, year, theme))
                else:
                    releases.extend(t.brickset_year(db, client, year))
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
    ) as exc:
        st.error(f"Brickset failed for {year} · {sources.message(exc)}. Retry to resume.")
        return
    finally:
        progress.empty()
    if not releases:
        st.info("No matching releases with US prices and piece counts.")
        return
    added = t.add_releases(db, releases)
    st.session_state["import_result"] = (
        f"Added {added:,} sets from {len(releases):,} eligible releases."
    )
    st.rerun()


def browse(db, items, watched, demo):
    if not demo:
        if result := st.session_state.pop("import_result", None):
            st.success(result)
        if sources.ready("Brickset"):
            years = t.release_years()
            left, right = st.columns([3, 2], vertical_alignment="center")
            left.caption(
                "Expand your saved catalog with the last 10 years of Brickset releases "
                "with US retail prices and piece counts. Existing prices are preserved."
            )
            if right.button(f"Add {years[-1]}–{years[0]} releases", width="stretch"):
                import_brickset(db, years)
        with st.expander("Add or update sets"):
            st.caption(
                "Paste rows using the catalog.csv header. Use original US retail dollars. Matching numbers replace existing catalog entries."
            )
            text = st.text_area(
                "Catalog CSV", value="number,name,theme,year,pieces,msrp,source,min_age\n"
            )
            if st.button("Save catalog rows"):
                try:
                    batch = [Set.model_validate(row) for row in csv.DictReader(StringIO(text))]
                    if not batch:
                        raise ValueError()
                    with db:
                        for item in batch:
                            if item.min_age is None and item.number in items:
                                item.min_age = items[item.number].min_age
                            t.save_item(db, item)
                    st.rerun()
                except (ValueError, csv.Error):
                    st.error(
                        "Check each field against catalog.csv. Use numeric set IDs, e.g. 10316."
                    )
            if sources.ready("Brickset"):
                y = st.number_input(
                    "Brickset year", 1950, datetime.now().year, value=datetime.now().year
                )
                theme = st.text_input("Optional Brickset theme")
                if st.button("Import Brickset retail catalog"):
                    import_brickset(db, [y], theme.strip())
            else:
                st.caption("Add BRICKSET_KEY to enable year and theme imports.")
    search, theme_box, year_box = st.columns([2, 1.5, 1])
    q = (
        search.text_input("Find a set or theme", placeholder="Name, number or theme")
        .strip()
        .casefold()
    )
    themes = theme_box.multiselect("Theme", sorted({i.theme for i in items.values()}))
    years = year_box.multiselect(
        "Release year", sorted({i.year for i in items.values()}, reverse=True)
    )
    low, high, age, sort_box, direction = st.columns([1, 1, 1, 1.4, 1.2])
    minimum = low.number_input("Min pieces", 0, value=None)
    maximum = high.number_input("Max pieces", 1, value=None)
    builder = age.number_input(
        "Builder age",
        1,
        99,
        value=None,
        help="Show sets whose recommended minimum age is at or below this age. Excludes unknown ages.",
    )
    orders = {
        "Release year": lambda i: i.year,
        "Theme": lambda i: i.theme.casefold(),
        "Pieces": lambda i: i.pieces,
        "Recommended age": lambda i: i.min_age,
        "US retail": lambda i: i.msrp,
        "Name": lambda i: i.name.casefold(),
        "Set number": lambda i: (int(i.code), int(i.variant.split("-")[1])),
    }
    order = sort_box.selectbox("Sort by", list(orders))
    descending = direction.selectbox("Order", ["Descending", "Ascending"]) == "Descending"
    filt = [
        i
        for i in items.values()
        if (not themes or i.theme in themes)
        and (not years or i.year in years)
        and (minimum is None or i.pieces >= minimum)
        and (maximum is None or i.pieces <= maximum)
        and (builder is None or i.min_age is not None and i.min_age <= builder)
        and q in f"{i.number} {i.name} {i.theme}".casefold()
    ]
    if not filt:
        st.info("No sets match these filters. Try a wider range or clear the search.")
        return
    if order == "Recommended age":
        unknown = [i for i in filt if i.min_age is None]
        filt = [i for i in filt if i.min_age is not None]
    else:
        unknown = []
    filt.sort(key=orders[order], reverse=descending)
    filt.extend(unknown)
    st.caption(
        f"{len(filt):,} of {len(items):,} sets · Age is the recommended minimum where available."
    )
    st.dataframe(
        [
            {
                "Set": v.number,
                "Name": v.name,
                "Theme": v.theme,
                "Year": v.year,
                "Pieces": v.pieces,
                "Age": v.min_age,
                "US retail": float(v.msrp),
                "MSRP basis": "Original" if v.verified else "Verify launch",
                "Target": money(watched[v.number])
                if watched.get(v.number)
                else "Watching"
                if v.number in watched
                else "",
            }
            for v in filt
        ],
        hide_index=True,
        column_config={
            "US retail": st.column_config.NumberColumn(format="$%.2f"),
            "Age": st.column_config.NumberColumn(format="%g+"),
        },
        width="stretch",
    )
    n = st.selectbox(
        "Inspect or watch", [v.number for v in filt], format_func=lambda x: label(items, x)
    )
    i = items[n]
    if i.source.startswith("https://"):
        st.link_button("View price source", i.source)
    search_links(i)
    comparison_links(i)
    if demo:
        return
    st.button("Compare stores", on_click=open_comparison, args=(n,))
    watch_editor(db, n, watched.get(n), t.item_targets(db).get(n))


def watch_editor(db, n, goal, item_goal):
    left, right = st.columns(2)
    target = left.number_input(
        "Target delivered price ($) • optional",
        0.01,
        value=float(goal) if goal else None,
        key="target" + n,
    )
    item_target = right.number_input(
        "Item price alert ($) • optional",
        0.01,
        value=float(item_goal) if item_goal else None,
        key="item_target" + n,
    )
    st.caption(
        f"Alerts require {t.MIN_ALERT_PIECES}+ pieces and at least {t.MIN_ALERT_DISCOUNT}% off. "
        "Optional targets narrow these alerts. Item prices can exclude shipping."
    )
    if st.button("Save to watchlist", type="primary", key="save_watch" + n):
        t.save_watch(db, n, target, item_target)
        st.session_state["watch_saved"] = n
        st.rerun()
    if st.session_state.get("watch_saved") == n:
        st.success("Watchlist saved.")
        del st.session_state["watch_saved"]


def open_comparison(number):
    st.session_state["navigation"] = "Compare stores"
    st.session_state["compare_set"] = number


def compare_stores(db, items, cfg, demo):
    quoted = {row[0] for row in db.execute("SELECT DISTINCT number FROM offers")}
    options = sorted(items, key=lambda number: number not in quoted)
    n = st.selectbox(
        "Compare set", options, format_func=lambda x: label(items, x), key="compare_set"
    )
    item = items[n]
    links = retailer_links(item)
    st.caption(f"{item.theme} · {item.pieces:,} pieces · US retail {money(item.msrp)} · New sets")
    for col, (name, url) in zip(st.columns(4), links.items()):
        col.link_button(f"Search {name}", url, width="stretch")
    search_links(item, "compare", "Sealed")
    if not demo:
        if st.button("Refresh this set", disabled=not cfg.zip_code, type="primary"):
            with st.spinner(f"Checking set {n}…"):
                schedule.refresh(db, n)
            st.rerun()
        with st.expander("Add or update checkout prices", expanded=n not in quoted):
            st.caption(
                "Enter prices for available new sets. Blank item prices keep existing quotes. Enter 0 for free shipping or no fees."
            )
            with st.form("retail-" + n, clear_on_submit=True):
                data = {}
                for col, name in zip(st.columns(4), links):
                    col.markdown(f"**{name}**")
                    data[name] = [
                        col.number_input(f"{name} {field} ($)", minimum, value=None)
                        for field, minimum in (("item", 0.01), ("shipping", 0.0), ("fees", 0.0))
                    ]
                if st.form_submit_button("Save prices", type="primary"):
                    if not cfg.zip_code:
                        st.error("Save a delivery ZIP in Settings first.")
                    else:
                        try:
                            count = t.save_prices(db, item, data, links, cfg.zip_code, int(time()))
                            if count:
                                st.success(f"Saved {count} checkout quotes.")
                            else:
                                st.info("Enter at least one item price.")
                        except ValidationError:
                            st.error("Check each amount and use at most two decimal places.")
    now = int(time())
    rows = []
    for _, offer, result, _, origin, seen in t.store_quotes(db, cfg, n, now):
        rows.append(
            {
                "Store": offer.market,
                "Seller": offer.seller or "Check store",
                "Item": float(offer.price),
                "Shipping": float(offer.shipping) if offer.shipping is not None else None,
                "Fees": float(offer.fees) if offer.fees is not None else None,
                "Delivered": float(offer.total) if offer.total is not None else None,
                "Source": "Brickset RSS"
                if offer.market == "Amazon" and origin == "Live"
                else origin,
                "As of": t.when(seen),
                "Status": result.grade,
                "Link": offer.url or None,
            }
        )
    if rows:
        prices = [r["Delivered"] for r in rows if r["Delivered"] is not None]
        a, b = st.columns(2)
        a.metric("Lowest item price", money(min(r["Item"] for r in rows)))
        b.metric("Lowest known delivered total", money(min(prices)) if prices else "—")
        st.dataframe(
            rows,
            hide_index=True,
            width="stretch",
            column_config={
                **{
                    k: st.column_config.NumberColumn(format="$%.2f")
                    for k in ("Item", "Shipping", "Fees", "Delivered")
                },
                "Link": st.column_config.LinkColumn(display_text="Open"),
            },
        )
        st.caption(
            "Prices before sales tax. Missing charges leave the delivered total blank. Check seller, condition and stock before buying."
        )
    else:
        st.info("No recent quotes for this set. Save a price above or refresh listings.")
    st.caption(
        "Amazon discounts come from [Brickset Bargain Watch](https://brickset.com/feed/amazon/us) for the past 24 hours. Retail checkout quotes expire after 24 hours. Marketplace listings expire after five hours."
    )
    if not demo:
        watch_editor(db, n, t.watchlist(db).get(n), t.item_targets(db).get(n))


def history(db, items):
    observed = {
        r[0] for r in db.execute("SELECT number FROM history UNION SELECT number FROM item_history")
    }
    n = st.selectbox(
        "Set history",
        sorted(items, key=lambda k: k not in observed),
        format_func=lambda x: label(items, x),
    )
    cond = st.radio("Condition history", ["Sealed", "Complete used"], horizontal=True)
    st.link_button("Compare eBay sold listings", sources.sold_url(items[n], cond))
    now = int(time())
    b = t.benchmark(db, n, cond, now)
    if b:
        st.write(
            f"BrickLink · {b.count} US single-unit sale records · median {money(b.median)} before shipping"
        )
    delivered = t.observations(db, n, cond, now, False)
    asking = t.observations(db, n, cond, now, True)
    basis = st.radio(
        "Price basis", ["Delivered", "Item only"], index=0 if delivered else 1, horizontal=True
    )
    prices = delivered if basis == "Delivered" else asking
    if not prices:
        st.info(
            "No matching observations yet. Refresh listings or save a checkout quote to start tracking."
        )
        return
    for col, window in zip(st.columns(3), t.price_windows(prices, now)):
        change = window["Change"]
        col.metric(window["Window"] + " · low", money(window["Low"]))
        col.caption(f"Average {money(window['Average'])} · {window['Checks']} checks")
        col.write(f"{change:+.1f}% first to latest" if change is not None else "Trend pending")
    days = st.radio(
        "Chart window", [30, 90, 180], index=2, horizontal=True, format_func=lambda x: f"{x} days"
    )
    visible = [
        (datetime.fromtimestamp(seen), float(price))
        for seen, price in prices
        if seen >= now - days * t.DAY
    ]
    if visible:
        dates, values = zip(*visible)
        chart = go.Figure(
            go.Scatter(x=dates, y=values, mode="lines+markers", name=basis, line_color="#006354")
        )
        chart.add_hline(y=float(items[n].msrp), annotation_text="US retail", line_dash="dot")
        chart.update_layout(
            yaxis_tickprefix="$", height=350, margin={"t": 20, "l": 12, "b": 16, "r": 12}
        )
        st.plotly_chart(chart)
    else:
        st.info("No checks in this window.")
    st.caption(
        "Each point is the lowest observed asking price per check. Averages and changes use those points. Item prices exclude shipping and fees."
    )


def alert_controls(cfg):
    st.write(f"**{t.MIN_ALERT_PIECES}+ pieces · {t.MIN_ALERT_DISCOUNT}% off or more**")
    st.caption(
        "Every live refresh checks this rule across the sets it finds. Prices include shipping and "
        "fees when known. Item-only alerts and catalog prices awaiting MSRP verification are labeled."
    )
    if sys.platform != "darwin":
        st.info("Desktop notifications require macOS. Recent alerts appear below.")
        return
    enabled = schedule.active()
    st.write("**Four-hour checks** · " + ("Active" if enabled else "Off"))
    st.caption(
        "Refresh listings to check now. Scheduled checks run while you are signed in to macOS. Set price targets on your watchlist."
    )
    a, b = st.columns(2)
    if a.button(
        "Disable scheduled checks" if enabled else "Enable scheduled checks",
        disabled=not enabled and not cfg.zip_code,
    ):
        result = subprocess.run(
            [sys.executable, str(t.ROOT / "schedule.py"), "disable" if enabled else "enable"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            st.error(
                result.stderr.strip().splitlines()[-1]
                if result.stderr.strip()
                else "Could not change schedule."
            )
        else:
            st.rerun()
    if b.button("Send test notification"):
        if schedule.desktop("Price alert test · notifications are ready."):
            st.success(
                "Sent to macOS. If no banner appears, check Notifications in System Settings."
            )
        else:
            st.error("macOS could not deliver the test notification.")
    st.subheader("Recent alerts")


def configure(db, cfg, items):
    st.caption(
        "Credentials are loaded from the project's .env. Restart after changing keys. Connected status requires a successful refresh."
    )
    for name, keys in sources.KEYS.items():
        if name == "eBay" and sources.ebay_sandbox():
            st.text("eBay  •  Sandbox keys detected. Live search requires production keys.")
            continue
        st.text(
            name
            + "  •  "
            + ("Keys present" if sources.ready(name) else "Add " + " and ".join(keys))
        )
    st.caption("API setup guides")
    st.markdown(
        "[eBay](https://developer.ebay.com/api-docs/buy/buy-requirements.html) · [Brick Owl](https://www.brickowl.com/user/api_keys) · [Brickset](https://brickset.com/article/52666) · [BrickLink](https://www.bricklink.com/v2/api/welcome.page) · [BrickEconomy](https://www.brickeconomy.com/api-reference.aspx)"
    )
    with st.form("config"):
        zipcode = st.text_input("US delivery ZIP", cfg.zip_code, max_chars=5)
        themes = st.multiselect(
            "Search these themes plus watched sets · leave empty for all",
            sorted({i.theme for i in items.values()} | set(cfg.themes)),
            default=cfg.themes,
        )
        used = st.checkbox("Include complete used listings", cfg.used)
        l, r = st.columns(2)
        pos = l.number_input("Minimum positive (%)", 0.0, 100.0, float(cfg.positive))
        score = r.number_input("Minimum feedback score", 1, value=cfg.feedback)
        st.subheader("Both discount requirements must be met")
        tiers = []
        for (floor, _, _), tier in zip(BANDS, cfg.tiers):
            a, b = st.columns(2)
            p = a.number_input(f"MSRP from ${floor} · % off", 0.0, 100.0, float(tier.percent))
            save = b.number_input(
                f"MSRP from ${floor} · dollars saved", 0.0, value=float(tier.savings)
            )
            tiers.append(Tier(percent=p, savings=save))
        if st.form_submit_button("Save settings", type="primary"):
            if not re.fullmatch(r"\d{5}", zipcode):
                st.error("Enter five digits.")
            else:
                t.save_config(
                    db,
                    Settings(
                        zip_code=zipcode,
                        positive=pos,
                        feedback=score,
                        themes=themes,
                        used=used,
                        tiers=tiers,
                    ),
                )
                st.rerun()


def main():
    with st.sidebar:
        st.markdown("### 🧱 LEGO Deal Finder")
        demo = st.toggle("Explore demo", key="demo")
        choices = [
            "Deals",
            "Explore discounts",
            "Browse sets",
            "Watchlist",
            "Price history",
            "Compare stores",
            "Alerts",
            "Settings",
            "Check a listing",
        ]
        if demo and st.session_state.get("navigation") not in choices[:6]:
            st.session_state["navigation"] = "Deals"
        page = st.radio(
            "Menu",
            choices if not demo else choices[:6],
            key="navigation",
            label_visibility="collapsed",
        )
    with closing(preview() if demo else t.connect()) as db:
        cfg = t.settings(db)
        items = t.catalog(db)
        watched = t.watchlist(db)
        with st.sidebar:
            if not demo:
                if st.button(
                    "Refresh listings",
                    type="primary",
                    width="stretch",
                    disabled=not cfg.zip_code,
                ):
                    with st.spinner("Checking marketplaces…"):
                        schedule.refresh(db)
                    st.rerun()
                if not cfg.zip_code:
                    st.info("Set your delivery ZIP in Settings for live quotes.")
                if not sources.ready("Brick Owl") and (
                    not sources.ready("eBay") or sources.ebay_sandbox()
                ):
                    st.caption("Manual mode · add marketplace keys to search automatically.")
                for name, stamp, info in db.execute("SELECT * FROM runs"):
                    st.caption(f"{name} · {t.when(stamp)} · {info}")
            st.divider()
            st.caption("US prices · shipping included when known · sales tax excluded")
        if demo:
            st.warning(
                "DEMO   /   Fictional listings, sellers and history. Turn off Explore demo to use your own data."
            )
        st.title({"Deals": "Find your next build", "Browse sets": "Set catalog"}.get(page, page))
        if page == "Settings":
            configure(db, cfg, items)
        elif page == "Explore discounts":
            explore(db, items, cfg, demo)
        elif page == "Browse sets":
            browse(db, items, watched, demo)
        elif page == "Check a listing":
            checker(db, items, cfg)
        elif page == "Price history":
            history(db, items)
        elif page == "Compare stores":
            compare_stores(db, items, cfg, demo)
        elif page == "Alerts":
            alert_controls(cfg)
            rows = db.execute("SELECT * FROM notices ORDER BY id DESC LIMIT 100").fetchall()
            if not rows:
                st.info("Your first matching live offer will appear here.")
            for row in rows:
                st.text(t.when(row["seen"]) + " • " + row["summary"])
                if row["url"]:
                    st.link_button("View offer", row["url"], key=str(row["id"]))
        elif page == "Watchlist":
            if not watched:
                st.info("Open Browse sets to watch a set at your preferred delivered price.")
            item_goals = t.item_targets(db)
            for n, goal in watched.items():
                st.subheader(label(items, n))
                search_links(items[n])
                st.button("Compare stores", key="compare" + n, on_click=open_comparison, args=(n,))
                watch_editor(db, n, goal, item_goals.get(n))
                if st.button("Remove from watchlist", key=n):
                    t.remove_watch(db, n)
                    st.rerun()
        else:
            dashboard(items, cfg, t.listings(db, cfg), watched, demo)


main()
