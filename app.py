"""Local dashboard for LEGO Deal Finder."""

import csv
import re
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from html import escape
from io import StringIO
from time import time
from typing import get_args

import httpx
import plotly.graph_objects as go
import streamlit as st
from pydantic import ValidationError

import collection
import discovery
import ebay_history
import finder
import personal
import ratings
import schedule
import sources
import tracker as t
from deals import (
    BANDS,
    CONFIDENCE_WEIGHTS,
    AlertRules,
    Market,
    Offer,
    Set,
    Settings,
    StorePreferences,
    Tier,
    cents,
    complaints,
)
from sample import preview

st.set_page_config(page_title="LEGO Deal Finder", page_icon="🧱", layout="wide")
st.markdown(
    """<style>
.block-container{max-width:1370px;padding-top:3.6rem}
h1,h2,h3{letter-spacing:-.035em}
[data-testid="stMetric"]{background:#113348;color:#fff;padding:10px 14px;border-radius:12px;border-bottom:4px solid #efbd4b}
[data-testid="stMetricLabel"] p{color:#c7e3df}
[data-testid="stMetricValue"], [data-testid="stMetricValue"] *{color:#ffffff!important;font-size:1.55rem;font-weight:600}
[data-testid="stVerticalBlockBorderWrapper"]{background:white}
[data-testid="stSidebar"]{background:#edf2f0}
[data-testid="stMainBlockContainer"]{padding-top:2.5rem}
[class*="st-key-setcard_"]{background:white;box-shadow:0 2px 5px #122e4010;border-color:#dde3e2}
[class*="st-key-setcard_"] :is(button,a[role="button"]){padding-inline:0.45rem}
.pick{line-height:1.35}
.pick-art{display:grid;min-height:1.6rem;margin-bottom:12px}
.pick-tags{grid-area:1/1;display:flex;align-items:flex-start;justify-content:space-between;gap:3px;flex-wrap:wrap;z-index:1}
.pick-art img{grid-area:1/1;min-width:0;width:100%;height:148px;object-fit:contain;padding:8px 10px}
.pick-off{color:#fff;background:#006354;padding:4px 10px;font-size:.86rem;font-weight:700;border-radius:7px}
.pick-change{margin-left:auto;background:#ffdc86;color:#483000;font-weight:700;font-size:.83rem;border-radius:7px;padding:4px 9px}
.pick-meta{color:#586e78;font-weight:600;font-size:.76rem;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.pick-name{font-size:1.13rem;line-height:1.22;font-weight:700;letter-spacing:-.02em;margin:5px 0 7px;height:2.48em;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
.pick-line{display:flex;align-items:center;justify-content:space-between;gap:4px;flex-wrap:wrap}
.pick strong{color:#10293A;font-size:1.48rem;letter-spacing:-.04em}
.pick-stars{color:#895709;font-weight:700}
.pick-score{font-weight:700;color:#145448}
.pick-save,.pick-good{font-weight:650;color:#006354}
.pick-details{color:#516674;font-size:.81rem;margin-top:4px}
.pick-details b{color:#10293A}
.pick-check{color:#854816}
@media (max-width:1380px) {
 [data-testid="stMainBlockContainer"]{padding-inline:1.25rem}
}
@media (max-width:1200px) {
 [class*="st-key-setcard_"] :is(button,a[role="button"]){padding-inline:0.24rem}
 [class*="st-key-setcard_"] :is(button,a) p{font-size:.8rem}

 [data-testid="stMainBlockContainer"]{padding-inline:1rem}
 .pick-art img{height:135px}
}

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


def shipping_note(item, price, cfg):
    remaining = cfg.allowance(item.msrp, price)
    if remaining < 0:
        return f"{money(-remaining)} above your price ceiling before added charges"
    return f"Up to {money(remaining)} in added shipping and fees fits your discount settings"


def show_result(item, o, r, b, origin, seen, cfg):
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
            st.caption(f"{fan_label(item)} · Seller {r.reliability}")
            if o.condition == "Unconfirmed new":
                st.text(f"Reported by {t.price_source(o, origin)}")
            else:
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
                st.caption(
                    "Known cost"
                    if o.known_cost > o.price
                    else ("Reported price" if o.condition == "Unconfirmed new" else "Item price")
                )
                st.subheader(money(o.known_cost))
                if o.us_shipping is not None:
                    st.text(f"Includes {money(o.us_shipping)} US shipping estimate")
                st.caption(shipping_note(item, o.known_cost, cfg))
            else:
                st.caption("Delivered · pre-tax")
                st.subheader(money(o.total))
                st.caption(
                    f"{money(o.price)} + {money(o.shipping)} shipping + {money(o.fees)} fees"
                )
        with right:
            st.caption(r.grade)
            st.write(f"**Quality {r.score}/100** · Confidence {r.confidence_score}/100")
            if r.discount is not None:
                st.subheader(f"{r.discount:.1f}% off")
            basis = "MSRP" if item.verified else "US retail · verify launch"
            savings = f"  ·  Save {money(r.saved)}" if r.saved is not None else ""
            st.caption(f"{basis} {money(item.msrp)}{savings}")
            if o.url:
                st.link_button(
                    "Search Walmart ↗"
                    if origin == "BrickPicker"
                    else "Check price ↗"
                    if o.condition == "Unconfirmed new"
                    else "View listing ↗",
                    o.url,
                    key=prefix + "link",
                    type="primary",
                )
        if r.reasons:
            st.warning(" • ".join(r.reasons))
        rating = f"{o.positive}% positive" if o.positive is not None else "Rating unknown"
        volume = (
            f"{o.feedback_count:,} feedback entries"
            if o.feedback_count is not None
            else f"feedback score {o.feedback if o.feedback is not None else 'unknown'}"
        )
        review_label = (
            "User assessment"
            if origin == "Manual"
            else f"{o.comments_checked if o.comments_checked is not None else 'No'} reviews checked"
        )
        st.caption(
            f"{origin} · {t.when(seen)}   |   {o.seller or 'Seller unknown'} · {rating} · {volume}   |   {review_label}"
        )
        with st.expander("Scores, price comparison and seller checks"):
            score_details(r)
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


def owl_editor(item, offer, cfg):
    st.text(f"{offer.seller} · lot {offer.id} · {money(offer.price)} for one set")
    if offer.url:
        st.link_button("Check shipping on Brick Owl ↗", offer.url)
    st.caption(
        "Check the seller, lot and destination on Brick Owl. Enter the cost for one set. "
        "Use 0 only for confirmed free shipping or no fees. Leave unknown fees blank. "
        "Your quote applies for 24 hours while this listing, price and ZIP match."
    )
    token = t.owl_signature(item.number, offer, cfg.zip_code)
    with st.form(f"owl_{token}_{offer.shipping}_{offer.fees}"):
        a, b = st.columns(2)
        shipping = a.number_input(
            "Brick Owl shipping ($)",
            min_value=0.0,
            step=0.01,
            value=float(offer.shipping) if offer.shipping is not None else None,
        )
        fees = b.number_input(
            "Brick Owl fees ($)",
            min_value=0.0,
            step=0.01,
            value=float(offer.fees) if offer.fees is not None else None,
        )
        save = st.form_submit_button("Save shipping", type="primary")
        clear = offer.shipping is not None and st.form_submit_button("Remove quote")
    if not (save or clear):
        return
    if save and shipping is None:
        st.error("Enter the shipping charge first.")
        return
    try:
        with closing(t.connect()) as db:
            t.save_owl_quote(
                db, item.number, offer, cfg.zip_code, int(time()), None if clear else shipping, fees
            )
    except ValidationError:
        st.error("Enter nonnegative amounts with at most two decimal places.")
        return
    except ValueError as exc:
        st.error(str(exc))
        return
    if clear:
        message = "Removed shipping quote"
    else:
        cost = offer.price + cents(shipping) + cents(fees or 0)
        basis = "before fees and tax" if fees is None else "before tax"
        difference = "below" if cost <= item.msrp else "above"
        message = f"Saved shipping · {money(cost)} {basis} · {abs(100 * (1 - cost / item.msrp)):.1f}% {difference} retail"
    st.session_state.owl_message = f"Brick Owl · {item.number} · {offer.seller} · {message}"
    st.rerun()


def checkout_calculator(pick, cfg):
    with st.expander("Checkout calculator"):
        st.caption(
            "Enter only charges missing from the displayed cost. Enter zero if none apply. Estimates stay here and never change the listing or its score."
        )
        extra = st.number_input(
            "Additional shipping and fees ($)",
            min_value=0.0,
            value=float(pick.allowance) if pick.allowance else None,
            step=0.01,
            key=f"checkout_{pick.item.number}_{pick.offer.market}_{pick.price}_{pick.seen}_{pick.allowance}",
        )
        try:
            total = finder.checkout_total(pick, extra)
        except ValueError as exc:
            st.error(str(exc))
            return
        if total is None:
            return
        savings = pick.item.msrp - total
        remaining = cfg.allowance(pick.item.msrp, total)
        st.text(
            f"Estimated total before tax {money(total)} · {money(abs(savings))} {'below' if savings >= 0 else 'above'} retail ({abs(savings) * 100 / pick.item.msrp:.1f}%)"
        )
        if remaining >= 0:
            st.success(f"Meets both savings thresholds with {money(remaining)} to spare.")
        else:
            st.warning(f"Exceeds your price ceiling by {money(-remaining)}.")
        if pick.other_price is not None:
            gap = pick.other_price - total
            st.text(
                f"{money(abs(gap))} {'below' if gap >= 0 else 'above'} the known cost at {pick.other_store}. That store may also add charges."
            )


def comparison_note(m):
    if m.gap is None:
        return "No comparable store price"
    if m.gap == 0:
        return f"Same price at {m.other_store}"
    if m.gap < 0:
        return f"{money(-m.gap)} less at {m.other_store}"
    return f"{money(m.gap)} below {m.other_store}"


def price_timeline(pick):
    if not pick.daily_lows:
        return
    basis = "Delivered" if pick.offer.total is not None else "Item"
    days = len(pick.daily_lows)
    dates, prices = zip(*pick.daily_lows)
    with st.expander(f"{basis} price history · {days} tracked {'day' if days == 1 else 'days'}"):
        st.caption(
            f"Lowest {basis.lower()} price per recorded date across stores over the last 30 days · {pick.offer.condition}."
        )
        if days < 2:
            st.caption("At least two dates are needed to identify a tracked low.")
        else:
            chart = go.Figure(
                go.Scatter(
                    x=dates,
                    y=[float(price) for price in prices],
                    mode="lines+markers",
                    line_color="#006354",
                    hovertemplate="%{x} · $%{y:.2f}<extra></extra>",
                )
            )
            chart.update_layout(
                height=185,
                yaxis_tickprefix="$",
                xaxis_type="category",
                margin={"l": 12, "r": 12, "t": 10, "b": 12},
            )
            st.plotly_chart(
                chart, width="stretch", key=f"trend_{pick.item.number}_{pick.offer.market}"
            )
        st.text(
            f"Low {money(min(prices))} · High {money(max(prices))} · Latest {money(prices[-1])}"
        )
        if pick.offer.total is None:
            st.caption("Item history excludes separately quoted shipping and fees.")


@st.dialog("Hide from Top picks")
def hide_pick(pick, lowest):
    n = pick.item.number
    st.subheader(f"{n} · {pick.item.name}")
    option = st.radio("Hide this set", finder.HIDE_OPTIONS, key="duration_" + n)
    if option == finder.HIDE_OPTIONS[0]:
        st.write(
            f"Bring it back when a store beats {money(lowest)} for the same condition and the same known charges."
        )
        st.caption(
            "This uses the lowest comparable cost across all picks, including stores outside your filters."
        )
    st.caption(
        "This also hides the set from saved searches. Watchlist and alert settings stay unchanged."
    )
    if st.button("Hide set", type="primary"):
        with closing(t.connect()) as db:
            finder.hide_set(db, n, option, int(time()), finder.price_basis(pick), lowest)
        st.session_state.last_hidden = n
        st.rerun()


def hidden_controls(slot, db, items, hidden):
    with slot.popover(f"Hidden ({len(hidden)})", icon=":material/visibility_off:"):
        if not hidden:
            st.caption("Use the crossed-out eye on a card to hide a set.")
            return
        number = st.selectbox(
            "Hidden set", list(hidden), format_func=lambda n: label(items, n) if n in items else n
        )
        mode, stamp, _, price = hidden[number]
        if mode == finder.HIDE_OPTIONS[0]:
            st.text(f"Hidden until a comparable offer falls below {money(D(price))}.")
        elif mode == finder.HIDE_OPTIONS[1]:
            st.text(f"Hidden until {t.when(stamp + 7 * t.DAY)}.")
        else:
            st.text("Hidden until restored.")
        if st.button("Restore set", key="restore_hidden"):
            finder.restore_set(db, number)
            st.rerun()


def fan_label(item):
    if item.stars is None:
        return "☆ Unrated"
    return f"★ {item.stars:.1f}/5"


def rating_details(item, demo):
    with st.expander(f"Fan ratings · {fan_label(item)}"):
        st.caption(
            "Each fan site contributes one score. Set ratings are separate from offer prices and seller reliability."
        )
        for rating in item.ratings:
            count = f" · {rating.votes:,} votes" if rating.votes else " · via Brick Insights"
            st.markdown(
                f"[{rating.site}]({rating.url}) · ★ {rating.stars:.1f}/5{count} · {t.when(rating.checked)}"
            )
        if not item.ratings:
            st.caption("No numeric fan rating cached yet.")
        if not demo and st.button(
            "Check fan reviews",
            key="fan_check_" + item.number,
            help="Look for individual fan site scores via Brick Insights. Results are cached for four weeks.",
        ):
            with (
                closing(t.connect()) as db,
                httpx.Client(headers={"User-Agent": "PersonalLEGODealFinder/1.0"}) as client,
            ):
                results = ratings.refresh(
                    db, client, [item], int(time()), year_limit=0, review_limit=1
                )
                latest = t.catalog(db)[item.number]
            if latest.ratings != item.ratings:
                st.rerun()
            else:
                st.caption("No additional ratings. " + results.get("Brick Insights", ""))


def score_details(r):
    left, right = st.columns(2)
    with left:
        st.markdown(f"**Deal quality · {r.score}/100**")
        for name, maximum in r.price_weights.items():
            points = r.points[name]
            label = "No data" if points is None else f"{points}/{maximum}"
            st.progress(int(100 * (points or 0) / maximum), text=f"{name} · {label}")
        st.caption(
            "Only available price comparisons count. The score includes known charges and reported shipping estimates."
        )
    with right:
        st.markdown(f"**Purchase confidence · {r.confidence_score}/100 · {r.confidence}**")
        for name, maximum in CONFIDENCE_WEIGHTS.items():
            points = r.evidence[name]
            st.progress(int(100 * points / maximum), text=f"{name} · {points}/{maximum}")
        st.caption(
            "Missing evidence earns zero. Review flags cap confidence at 49, serious risks at 25. Check seller details and final costs."
        )


def explain_score(pick):
    r = pick.result
    with st.expander(
        f"Deal quality · {r.score}/100 · Purchase confidence · {r.confidence_score}/100"
    ):
        score_details(r)
        if r.comparison_store == "eBay history":
            st.caption(
                "Market comparison uses the median of daily eBay asking-price lows including estimated shipping. It earns up to 10 points."
            )
        elif r.comparison_store:
            st.caption(
                f"Using {r.comparison_store} as the comparable asking price. Store comparisons earn at most 10 market points."
            )
        elif r.points["Market comparison"] is not None:
            st.caption("Market comparison uses the US sold median from at least 10 sales.")
        if not pick.item.verified:
            st.caption("Confirm the launch MSRP before relying on the discount.")
        if pick.offer.total is None:
            st.caption("The price includes known charges. Unknown charges can reduce your savings.")


def ebay_details(pick, demo):
    """Keep third-party estimates separate from actual shipping and buyer feedback."""
    o = pick.offer
    if o.us_shipping is None:
        return
    r = pick.result
    n = pick.item.number
    with st.expander("eBay asking prices · prior 90 days", expanded=True):
        st.caption(
            f"[BrickDiscounts]({ebay_history.set_url(n)}) tracks daily lows for new, fixed-price listings including estimated US shipping. Check seller, contents, condition, fees and shipping to your ZIP."
        )
        if o.reported_positive_floor is not None:
            st.caption(
                f"This exact listing also appeared in the [98%+ seller feed]({discovery.EBAY_DEALS}). The source does not supply the seller’s exact rating or feedback score."
            )
        if r.ebay_days:
            cols = st.columns(3)
            cols[0].metric("Current incl. US estimate", money(o.known_cost))
            cols[1].metric("Prior low", money(r.ebay_low))
            cols[2].metric("Median daily low", money(r.ebay_typical))
            st.text(
                f"{abs(r.ebay_discount):.1f}% {'below' if r.ebay_discount >= 0 else 'above'} the typical daily low · {r.ebay_days} observed days · excludes today"
            )
            with closing(t.connect()) as db:
                points = ebay_history.windows(db, int(time())).get(n, {})
            if points:
                days = range(min(points), max(points) + 1)
                chart = go.Figure(
                    go.Scatter(
                        x=[datetime.fromtimestamp(day * t.DAY, UTC).date() for day in days],
                        y=[float(points[day]) if day in points else None for day in days],
                        connectgaps=False,
                        mode="lines+markers",
                        line_color="#006354",
                        hovertemplate="%{x} · $%{y:.2f}<extra></extra>",
                    )
                )
                chart.add_hline(
                    y=float(o.known_cost), line_dash="dot", annotation_text="Current offer"
                )
                chart.update_layout(
                    height=190, yaxis_tickprefix="$", margin={"l": 15, "r": 15, "t": 20, "b": 15}
                )
                st.plotly_chart(chart, width="stretch", key="ebay_chart_" + n)
        elif not demo:
            st.caption("At least 14 observed days and a recent quote are needed to compare prices.")
            if st.button("Check eBay history", key="check_ebay_history_" + n):
                with (
                    closing(t.connect()) as db,
                    httpx.Client(headers={"User-Agent": "PersonalLEGODealFinder/1.0"}) as client,
                ):
                    now = int(time())
                    report = ebay_history.refresh(db, client, [n], now, limit=1)
                    if n in ebay_history.windows(db, now):
                        st.rerun()
                    st.caption(f"History unavailable or too short · {report}")


def finder_card(group, cfg, photos, visit):
    m = group[0]
    item, offer = m.item, m.offer
    complete = offer.total is not None
    if m.result.qualifies:
        status = "Qualifies"
    elif offer.market == "Brick Owl" and m.origin == "Live" and offer.shipping is not None:
        status = f"Your shipping {money(offer.shipping)} · " + (
            "review" if complete else "check fees"
        )
    elif complete:
        status = "Delivered · review"
    elif offer.us_shipping is not None:
        status = f"Incl. {money(offer.us_shipping)} US shipping est."
    elif cfg.stores.owl_rate(offer) and m.allowance:
        status = "Est. shipping & fees · verify"
    elif offer.shipping is None and offer.fees is None:
        status = "Check shipping & fees"
    else:
        status = "Check shipping" if offer.shipping is None else "Check fees"
    photo = ""
    if photos:
        # Set.variant contains only validated digits and a hyphen. The purchase link stays separate.
        photo = f'<img loading="lazy" referrerpolicy="no-referrer" src="https://images.brickset.com/sets/images/{item.variant}.jpg" alt="Set {item.number}">'
    reference = "MSRP" if item.verified else "Retail"
    condition = " · Used" if offer.condition == "Complete used" else ""
    name = escape(item.name)
    change = visit.change(m) if visit else ""
    if visit and not change and any(visit.change(other) for other in group[1:]):
        change = "Store update"
    history_tag = ""
    if len(m.daily_lows) >= 2:
        basis = "Item" if offer.total is None else "Delivered"
        low = min(price for _, price in m.daily_lows)
        label = f"At {basis.lower()} low" if m.at_low else f"{basis} low {money(low)}"
        style = "pick-good" if m.at_low else ""
        history_tag = f'<span class="{style}">{label} · {len(m.daily_lows)} dates tracked</span>'
    if m.result.ebay_days:
        delta = m.result.ebay_discount
        typical = f"{abs(delta):.1f}% {'below' if delta >= 0 else 'above'} typical"
        label = "At eBay low" if m.result.at_ebay_low else f"Low {money(m.result.ebay_low)}"
        style = "pick-good" if m.result.at_ebay_low else ""
        history_tag = f'<span class="{style}">{label}</span> · {typical}'
    estimate = (
        f'<div class="pick-details pick-check">{money(m.price)} known + {money(m.allowance)} estimated</div>'
        if m.allowance
        else ""
    )
    if visit and visit.drop(m):
        change += f" · {visit.drop(m, percent=True):.1f}%"
    badge = f'<span class="pick-change">{escape(change)}</span>' if change else ""
    st.html(f"""
        <div class="pick">
          <div class="pick-art">{photo}
            <div class="pick-tags"><span class="pick-off">{"Est. " if m.allowance else ""}{m.display_percent:.1f}% off</span>{badge}</div>
          </div>
          <div class="pick-meta">{escape(item.theme)} · #{item.number} · {item.pieces:,} pcs{condition}</div>
          <div class="pick-name" title="{name}">{name}</div>
          <div class="pick-line pick-details"><span class="pick-stars" title="Fan rating for the set">{fan_label(item)}</span><span class="pick-score" title="Deal quality">Quality {m.result.score}/100</span></div>
          <div class="pick-line"><strong>{money(m.display_cost)}</strong>
            <span class="pick-save">Save {money(m.display_savings)}</span></div>
          {estimate}
          <div class="pick-line pick-details"><b>{escape(offer.market)}</b>
            <span>{reference} {money(item.msrp)}</span></div>
          <div class="pick-details" title="Best other store for this condition with the same known charges, across all current picks">{escape(comparison_note(m))}</div>
          <div class="pick-line pick-details"><span>Seller · {m.result.reliability}</span><span>Confidence {m.result.confidence_score}/100</span></div>
          <div class="pick-line pick-details" style="min-height:1.1rem">{history_tag}</div>
          <div class="pick-line pick-details"><span class="{"pick-good" if m.result.qualifies else "pick-check"}">{escape(status)}</span>
            <span>{t.when(m.seen)}</span></div>
        </div>""")


def open_pick(db, group, quotes, cfg, filters, demo, visit):
    alternatives = finder.more_stores(group, quotes, cfg, filters)
    history = finder.previous_lows(db, group + alternatives)
    inspect_pick(group, cfg, demo, history, visit, alternatives)


@st.dialog("Compare offers", width="large")
def inspect_pick(group, cfg, demo, history, visit, alternatives):
    item = group[0].item
    n = item.number
    st.subheader(f"{n} · {item.name}")
    reference = "Verified launch MSRP" if item.verified else "Catalog retail · verify launch MSRP"
    st.caption(f"{item.theme} · {item.pieces:,} pieces · {reference} {money(item.msrp)}")
    extra_markets = set()
    if alternatives and st.checkbox(
        f"Include other stores outside my filters ({len(alternatives)})",
        key="more_stores_" + n,
        help="Show additional discounted offers for the same advertised condition. Seller, delivery and purchase confidence requirements still apply.",
    ):
        extra_markets = {m.offer.market for m in alternatives}
        group = group + alternatives
    rows = []
    estimated = any(m.allowance for m in group)
    for m in sorted(group, key=lambda m: (m.display_cost, m.offer.total is None)):
        offer = m.offer
        rows.append(
            {
                "Store": offer.market,
                **(
                    {"Outside filters": "Yes" if offer.market in extra_markets else ""}
                    if extra_markets
                    else {}
                ),
                **({"Since visit": visit.change(m) or "—"} if visit else {}),
                **({"With estimate": float(m.display_cost)} if estimated else {}),
                "Known cost": float(m.price),
                "Off": float(m.display_percent),
                "Shipping": money(offer.shipping)
                if offer.us_shipping is None
                else f"{money(offer.us_shipping)} US est.",
                "Fees": money(offer.fees),
                "Condition": t.advertised_condition(offer, m.origin),
                "Deal quality": m.result.score,
                "Purchase confidence": m.result.confidence_score,
                "Reliability": m.result.reliability,
                "Positive": f"{offer.positive}%" if offer.positive is not None else "Unknown",
                "Source": t.price_source(offer, m.origin),
                "Checked": t.when(m.seen),
                "Offer": offer.url or None,
            }
        )
    st.dataframe(
        rows,
        hide_index=True,
        width="stretch",
        column_config={
            "Known cost": st.column_config.NumberColumn(format="$%.2f"),
            "With estimate": st.column_config.NumberColumn(format="$%.2f"),
            "Off": st.column_config.NumberColumn(format="%.1f%%"),
            "Offer": st.column_config.LinkColumn(display_text="Open"),
        },
    )
    st.caption(
        (
            "Sorted by estimated cost. Discounts include your allowance only where charges are missing. "
            if estimated
            else "One offer per store, sorted by known cost. "
        )
        + "Reported prices may include shipping. Confirm unknown costs at checkout."
    )
    labels = [m.offer.market for m in group]
    selected = (
        st.selectbox("Store to inspect", labels, key="inspect_store_" + n)
        if len(labels) > 1
        else labels[0]
    )
    if selected in extra_markets:
        st.info(
            "This store is outside your current results. Your filters and alerts are unchanged."
        )
    pick = group[labels.index(selected)]
    offer = pick.offer
    left, right = st.columns(2)
    with left:
        st.markdown(f"**{selected} · {money(pick.price)}**")
        if offer.us_shipping is not None:
            st.text(
                f"{money(offer.price)} item + {money(offer.us_shipping)} US shipping estimate · confirm fees"
            )
        if visit and visit.drop(pick):
            st.text(
                f"Previously {money(visit.previous(pick))} · down {money(visit.drop(pick))} ({visit.drop(pick, percent=True):.1f}%)"
            )
        if offer.total is None:
            if pick.allowance:
                st.text(
                    f"Estimated {money(pick.display_cost)} with {money(pick.allowance)} for missing charges."
                )
            st.write(shipping_note(item, pick.price, cfg))
        else:
            st.write(f"Delivered price target {money(cfg.ceiling(item.msrp))}")
        low = history[selected]
        if low is not None:
            basis = "delivered" if offer.total is not None else "item"
            st.caption(f"Previous 30-day {basis} low {money(low)} · {offer.condition}")
    with right:
        direct = pick.result.reliability == "LEGO direct"
        st.text(offer.seller or ("LEGO US" if direct else "Seller unknown"))
        feedback = (
            f"{offer.positive}% positive"
            if offer.positive is not None
            else "Exact positive rating unknown"
        )
        if offer.feedback is not None:
            feedback += f" · Feedback score {offer.feedback:,}"
        elif offer.feedback_count is not None:
            feedback += f" · {offer.feedback_count:,} feedback entries"
        st.text(feedback)
        st.caption(
            f"{pick.result.grade} · Quality {pick.result.score}/100 · Confidence {pick.result.confidence_score}/100"
        )
        checked = (
            f"{offer.comments_checked} recent buyer comments checked"
            if offer.comments_checked is not None
            else "No recent comment data"
        )
        st.caption(f"Seller reliability · {pick.result.reliability} · {checked}")
        if not pick.result.reliable:
            st.caption(
                "Official LEGO sale listing. No feedback score supplied."
                if direct
                else f"Verify the seller at checkout. Your minimums are {cfg.positive}% positive and a feedback score of {cfg.feedback:,}. A review count alone cannot meet them."
            )
        else:
            st.caption(
                "Strong requires at least 99.5% positive, 500 feedback and 10 recent buyer comments checked, plus your seller minimums."
            )
    if pick.result.reliability == "Walmart reported":
        st.caption(
            "BrickDeals lists Walmart.com as the seller. Confirm the seller on the product page. This label adds no feedback points."
        )
    if not demo and pick.origin == "Live" and offer.market == "Brick Owl":
        with st.expander("Brick Owl shipping", expanded=True):
            owl_editor(item, offer, cfg)
    ebay_details(pick, demo)
    explain_score(pick)
    rating_details(item, demo)
    price_timeline(pick)
    if offer.total is None:
        checkout_calculator(pick, cfg)
    if not demo:
        with st.expander("My collection"), closing(t.connect()) as own_db:
            personal.ownership_editor(own_db, n, "inspect")
        # Dialog reruns can outlive the main dashboard connection.
        with st.expander("Watch this set or edit price targets"), closing(t.connect()) as watch_db:
            watch_editor(watch_db, n, t.watchlist(watch_db).get(n), t.item_targets(watch_db).get(n))
    if pick.result.reasons:
        st.warning(" · ".join(pick.result.reasons))
    with st.container(horizontal=True):
        if offer.url:
            st.link_button("Open offer ↗", offer.url, type="primary")
        if not demo and st.button("Verify this listing"):
            start_verification(n, offer)
            st.rerun()
        if st.button("Full store comparison"):
            open_comparison(n)
            st.rerun()


def reset_finder():
    for key in list(st.session_state):
        if key.startswith("find_"):
            del st.session_state[key]


def apply_search(filters):
    reset_finder()
    # Rebuild quick filters from the effective limits so numeric inputs stay editable.
    quick = [
        name
        for name, active in (
            ("30%+ off", filters.percent == t.MIN_ALERT_DISCOUNT),
            ("201+ pieces", filters.pieces == t.MIN_ALERT_PIECES),
            ("My thresholds", filters.thresholds),
            ("Delivered only", filters.delivered),
            ("Watchlist", filters.watchlist),
        )
        if active
    ]
    st.session_state.update(
        find_query=filters.search,
        find_sort=filters.sort,
        find_quick=quick,
        find_budget=float(filters.budget) if filters.budget is not None else None,
        find_allowance=float(filters.allowance),
        find_gap=float(filters.min_gap) if filters.min_gap is not None else None,
        find_theme=list(filters.themes),
        find_store=list(filters.stores),
        find_off=0 if "30%+ off" in quick else filters.percent,
        find_pieces=0 if "201+ pieces" in quick else filters.pieces,
        find_saved=filters.savings,
        find_verified=filters.verified,
        find_seller=filters.trusted,
        find_screened=filters.screened,
        find_shipping_shown=filters.shipping_shown,
        find_ebay_low=filters.ebay_low,
        find_tracked_low=filters.tracked_low,
        find_min_score=filters.min_score,
        find_min_confidence=filters.min_confidence,
        find_hide_owned=filters.hide_owned,
        find_group=filters.group_id,
        find_min_stars=float(filters.min_stars),
    )


def search_library(slot, db, filters, quotes, cfg, watched, visit):
    with slot.popover("Saved searches", icon=":material/bookmarks:"):
        preset = finder.Filters(
            percent=t.MIN_ALERT_DISCOUNT,
            pieces=t.MIN_ALERT_PIECES,
            screened=True,
            ebay_low=True,
            sort="Below typical eBay price",
        )
        count = len(finder.shortlist(quotes, cfg, preset, watched))
        st.button(
            f"Screened eBay lows ({count:,})",
            key="screened_lows",
            width="stretch",
            on_click=apply_search,
            args=(preset,),
        )
        st.caption(
            "201+ pieces · 30%+ off retail · reported 98%+ sellers · at or below the prior eBay low including estimated shipping. Confirm seller and checkout costs."
        )
        st.divider()
        if st.button("Use current filters at startup"):
            finder.set_default(db, filters)
            st.success("Startup filters saved.")
        st.button(
            "Restore startup filters", on_click=apply_search, args=(finder.default_filters(db),)
        )
        with st.form("save_search"):
            name = st.text_input(
                "Name this search", max_chars=60, placeholder="Star Wars under $100"
            )
            replace = st.checkbox("Replace an existing search with this name")
            if st.form_submit_button("Save current filters", type="primary"):
                try:
                    finder.save_search(db, name, filters, replace=replace)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.success("Search saved on this Mac.")
        searches = finder.saved_searches(db)
        if not searches:
            st.caption(
                "Save your filters and sort order here. Counts update with your current listings."
            )
            return
        st.caption("Select a search to apply its filters and sort order.")
        for name, saved in searches.items():
            matches = finder.shortlist(quotes, cfg, saved, watched)
            summary = f"{len(matches):,} matching"
            if visit:
                new, drops = finder.changes_since(matches, visit, finder.ranking(cfg, saved.sort))
                summary += f" · {len(new)} new · {len(drops)} price drops"
            st.button(
                name,
                key="load_search_" + name,
                width="stretch",
                on_click=apply_search,
                args=(saved,),
            )
            st.caption(summary)
        with st.expander("Remove a saved search"):
            selected = st.selectbox("Search to remove", list(searches), index=None)
            if st.button("Remove search", disabled=selected is None):
                finder.remove_search(db, selected)
                st.rerun()


def current_visit(db, quotes):
    # Keep one baseline for both grids, even when the user changes filters or pages.
    if "pick_visit" not in st.session_state:
        st.session_state.pick_visit = finder.start_visit(db, quotes, int(time()))
    return st.session_state.pick_visit


def visit_filters(db, quotes, groups, visit, rank, prefix="find_"):
    new, drops = finder.changes_since(groups, visit, rank)
    counts = {"All": len(groups), "New since last visit": len(new), "Price drops": len(drops)}
    tabs, action = st.columns([4, 1], vertical_alignment="center")
    mode = tabs.segmented_control(
        "Changes since last visit",
        list(counts),
        format_func=lambda option: f"{option} ({counts[option]:,})",
        default="All",
        label_visibility="collapsed",
        key=prefix + "changes",
    )
    if action.button(
        "Mark all seen",
        disabled=not new and not drops,
        help="Clear badges across Deals and For you, including sets hidden by filters.",
        key="mark_seen" if prefix == "find_" else prefix + "mark_seen",
    ):
        st.session_state.pick_visit = finder.start_visit(db, quotes, int(time()), mark_seen=True)
        for key in ("find_changes", "rec_changes"):
            st.session_state.pop(key, None)
        st.rerun()
    if mode == "New since last visit":
        groups = new
    elif mode == "Price drops":
        groups = drops
        if drops:
            order_box, amount_box, info = st.columns([1.3, 1, 2.5], vertical_alignment="bottom")
            order = order_box.selectbox(
                "Order price drops by",
                ["Current sort", "Largest $ drop", "Largest % drop"],
                key=prefix + "drop_sort",
            )
            minimum = amount_box.number_input(
                "Minimum drop ($)", min_value=0.0, step=1.0, format="%.2f", key=prefix + "drop_min"
            )
            info.caption(
                "Compared with the same store, condition and known charges at your last visit. Estimates are excluded."
            )
            groups = finder.rank_drops(drops, visit, rank, minimum=cents(minimum), order=order)
            if not groups:
                st.info("Lower the minimum drop to see smaller price changes.")
                return []
    if not groups:
        st.info(
            f"No matching {('price drops' if mode == 'Price drops' else 'new deals or stores')} since {t.when(visit.stamp)}. Choose All to see current deals."
        )
    return groups


def table_view(slot, key):
    if key not in st.session_state:
        st.session_state[key] = st.session_state.get("prefer_table", False)
    active = slot.checkbox(
        "Compact table", key=key, help="Compare matching sets, select rows and save them together."
    )
    st.session_state.prefer_table = active
    return active


def deal_table(
    db,
    groups,
    comparisons,
    cfg,
    watched,
    visit,
    *,
    quotes,
    filters,
    demo=False,
    reasons=None,
    destination=None,
):
    """Row selections belong to this exact ordering, never a replacement set after filtering."""
    prefix = "personal" if reasons is not None else "deals"
    picks = [g[0] for g in groups]
    rows = []
    for m in picks:
        item, o = m.item, m.offer
        cost = (
            "Delivered"
            if o.total is not None
            else "Estimated"
            if m.allowance or o.us_shipping is not None
            else "Incomplete"
        )
        rows.append(
            {
                "Set": f"{item.number} · {item.name}",
                "Store": o.market,
                "Price": float(m.display_cost),
                "Costs": cost,
                "Off": float(m.display_percent),
                "Save": float(m.display_savings),
                "Stars": float(item.stars) if item.stars else None,
                "Quality": m.result.score,
                "Confidence": m.result.confidence_score,
                "Seller": m.result.reliability,
                "Offer": o.url or None,
                **({"Since visit": visit.change(m) or "—"} if visit else {}),
                **({"Why": reasons[item.number].reason} if reasons is not None else {}),
                "Watched": item.number in watched,
                "Pieces": item.pieces,
                "Retail": float(item.msrp),
                "MSRP verified": item.verified,
                "Condition": t.advertised_condition(o, m.origin),
                "Extra allowance": float(m.allowance),
                "Checked": t.when(m.seen),
            }
        )
    st.caption(
        "Select rows to total one of each set or inspect an offer. Prices are before tax. Incomplete and estimated costs can change at checkout."
    )
    identity = tuple((m.item.number, m.offer.market, m.offer.id, m.display_cost) for m in picks)
    selection = st.dataframe(
        rows,
        hide_index=True,
        width="stretch",
        height=min(620, 39 + 35 * len(rows)),
        selection_mode="multi-row",
        on_select="rerun",
        key=f"{prefix}_grid_{hash(identity)}",
        column_config={
            "Set": st.column_config.TextColumn(width="medium", pinned=True),
            "Offer": st.column_config.LinkColumn(display_text="Open"),
            "Off": st.column_config.NumberColumn(format="%.1f%%"),
            "Stars": st.column_config.NumberColumn(format="%.1f ★"),
            **{
                name: st.column_config.NumberColumn(format="$%.2f")
                for name in ("Price", "Save", "Retail", "Extra allowance")
            },
        },
    )
    indices = selection.selection.rows
    if not indices:
        return
    chosen = [groups[i] for i in indices]
    numbered = {picks[i].item.number: i for i in indices}
    cost = sum(g[0].display_cost for g in chosen)
    saving = sum(g[0].display_savings for g in chosen)
    unknown = sum(g[0].offer.total is None for g in chosen)
    st.markdown(f"**{len(chosen)} selected · {money(cost)} before tax · Save {money(saving)}**")
    if unknown:
        st.caption(
            f"{unknown} of {len(chosen)} need confirmation of shipping or fees. Each offer is priced separately."
        )
    a, b, c = st.columns([3, 1, 1], vertical_alignment="bottom")
    n = a.selectbox(
        "Inspect selection",
        list(numbered),
        format_func=lambda n: f"{n} · {picks[numbered[n]].item.name}",
        key=prefix + "_inspect",
    )
    if b.button("Details", key=prefix + "_details", width="stretch"):
        group = comparisons[numbered[n]]
        open_pick(db, group, quotes, cfg, filters, demo, visit)
    c.download_button(
        "Selected CSV",
        finder.export_picks(chosen, cfg, visit),
        "selected-deals.csv",
        "text/csv",
        on_click="ignore",
    )
    if demo:
        return
    lists = collection.groups(db)
    options = [None, *lists, "new"]
    a, b, c = st.columns([2, 2, 1.5], vertical_alignment="bottom")
    gid = a.selectbox(
        "Add selection to",
        options,
        index=options.index(destination) if destination in options else 0,
        format_func=lambda i: (
            "All watched sets" if i is None else "Create a new list…" if i == "new" else lists[i]
        ),
        key=prefix + "_bulk_list",
    )
    name = (
        b.text_input("New list name", max_chars=50, key=prefix + "_new_list")
        if gid == "new"
        else None
    )
    if c.button("Watch selected", type="primary", key=prefix + "_bulk_save", width="stretch"):
        try:
            collection.add_watches(db, numbered, None if gid == "new" else gid, new_name=name)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state.bulk_saved = len(numbered)
            st.rerun()


def show_finder(db, quotes, cfg, watched, demo, library, hidden):
    visit = None
    if not demo and (saved_number := st.session_state.pop("watch_saved", None)):
        st.toast(f"Watchlist saved for set {saved_number}.")
    if not demo and quotes:
        visit = current_visit(db, quotes)
    all_quotes = quotes
    quotes = [m for m in quotes if m.item.number not in hidden]
    lowest = {}
    for m in quotes:
        key = (m.item.number, finder.price_basis(m))
        lowest[key] = min(m.price, lowest.get(key, m.price))
    if not demo and (number := st.session_state.pop("last_hidden", None)):
        a, b = st.columns([6, 1])
        a.info(f"Set {number} hidden. Restore it anytime in Hidden.")
        if b.button("Undo", key="undo_hidden"):
            finder.restore_set(db, number)
            st.rerun()
    search, budget, buffer, order = st.columns([1.85, 1, 1.15, 1.3])
    query = search.text_input("Find a set", placeholder="Name, number or theme", key="find_query")
    price = budget.number_input(
        "Max price ($)", min_value=0.01, value=None, placeholder="Any price", key="find_budget"
    )
    allowance = buffer.number_input(
        "Missing charges ($)",
        min_value=0.0,
        max_value=999999.99,
        step=1.0,
        format="%.2f",
        key="find_allowance",
        help="Set a combined allowance for missing costs. If a US shipping estimate is already included, only the difference is added. Complete quotes stay unchanged.",
    )
    allowance = cents(allowance)
    if allowance:
        st.caption(
            f"Allowing {money(allowance)} for missing charges. Included US shipping estimates count toward this amount. Scores, history and alerts use reported costs."
        )
    sort = order.selectbox(
        "Sort by",
        finder.SORTS,
        key="find_sort",
        help="Recommended puts qualifying offers first, then sets with 201+ pieces at least 30% off, then prices within your savings thresholds. Deal quality and purchase confidence break ties before discount size. Biggest store gap ranks the difference from the cheapest comparable offer at another store. Other sorts select each set’s best match for that sort.",
    )
    quick, more, reset = st.columns([6, 1.3, 1], vertical_alignment="center")
    pills = quick.pills(
        "Quick filters",
        ["30%+ off", "201+ pieces", "My thresholds", "Delivered only", "Watchlist"],
        selection_mode="multi",
        label_visibility="collapsed",
        key="find_quick",
    )
    reset.button(
        "Reset",
        icon=":material/restart_alt:",
        on_click=apply_search,
        args=(finder.Filters(),),
        key="clear_picks",
        type="tertiary",
    )
    with more.popover("Filters", icon=":material/tune:"):
        themes = st.multiselect(
            "Theme",
            sorted({m.item.theme for m in quotes}.union(st.session_state.get("find_theme", []))),
            key="find_theme",
        )
        stores = st.multiselect(
            "Store",
            sorted({m.offer.market for m in quotes}.union(st.session_state.get("find_store", []))),
            key="find_store",
        )
        off = st.number_input("Minimum discount (%)", 0, 100, key="find_off")
        savings = st.number_input("Minimum savings ($)", 0, key="find_saved")
        pieces = st.number_input("Minimum pieces", 0, key="find_pieces")
        gap = st.number_input(
            "Minimum savings vs. other stores ($)",
            0.0,
            value=None,
            key="find_gap",
            help="Uses the lowest known price at another store across all picks with the same condition and charge coverage. Zero includes ties. Leave blank to include sets with only one store.",
        )
        gid = None
        hide = True
        if not demo:
            gid = personal.group_selector(db, "Watchlist filter", "find_group")
            st.session_state.setdefault("find_hide_owned", True)
            hide = st.checkbox("Hide owned sets", key="find_hide_owned")
        min_confidence = st.number_input(
            "Minimum purchase confidence", 0, 100, key="find_min_confidence"
        )
        min_score = st.number_input("Minimum deal quality", 0, 100, key="find_min_score")
        min_stars = st.number_input(
            "Minimum fan stars",
            0.0,
            5.0,
            step=0.1,
            key="find_min_stars",
            help="Zero includes sets with no fan rating.",
        )
        shipping_shown = st.checkbox(
            "Shipping quoted or estimated",
            key="find_shipping_shown",
            help="Includes published US estimates. Delivered only still requires a complete checkout quote.",
        )
        screened = st.checkbox(
            "eBay · reported 98%+ sellers",
            key="find_screened",
            help="Exact listing matches in BrickDiscounts’ screened feed. Seller meets my minimums still requires actual feedback details.",
        )
        ebay_low = st.checkbox(
            "At or below prior eBay low",
            key="find_ebay_low",
            help="Includes estimated shipping. Requires at least 14 days of daily lows in the prior 90 days.",
        )
        tracked_low = st.checkbox(
            "At tracked low",
            key="find_tracked_low",
            help="At least two recorded dates in the last 30 days. Compares the same condition across stores, separating item prices from delivered totals.",
        )
        verified = st.checkbox("Verified MSRP only", key="find_verified")
        trusted = st.checkbox(
            "Seller meets my minimums",
            key="find_seller",
            help=f"Requires a seller name, {cfg.positive}% positive feedback and a feedback score of at least {cfg.feedback}.",
        )
        photos = st.checkbox(
            "Show set photos",
            value=True,
            key="finder_photos",
            help="Loads catalog photos from Brickset by set number. Check the listing for seller photos.",
        )
        st.caption(
            "My thresholds applies both savings rules to known costs. Delivered only requires both shipping and fees."
        )
    filters = finder.Filters(
        search=query,
        themes=tuple(themes),
        stores=tuple(stores),
        budget=D(str(price)) if price is not None else None,
        allowance=allowance,
        percent=max(off, t.MIN_ALERT_DISCOUNT if "30%+ off" in pills else 0),
        pieces=max(pieces, t.MIN_ALERT_PIECES if "201+ pieces" in pills else 0),
        savings=savings,
        min_gap=D(str(gap)) if gap is not None else None,
        delivered="Delivered only" in pills,
        thresholds="My thresholds" in pills,
        watchlist="Watchlist" in pills,
        verified=verified,
        trusted=trusted,
        screened=screened,
        shipping_shown=shipping_shown,
        ebay_low=ebay_low,
        tracked_low=tracked_low,
        min_score=min_score,
        hide_owned=hide,
        group_id=gid,
        min_confidence=min_confidence,
        min_stars=D(str(min_stars)),
        sort=sort,
    )
    if not demo:
        search_library(library, db, filters, quotes, cfg, watched, visit)
    if filters.screened or filters.ebay_low:
        st.caption(
            " · ".join(
                label
                for active, label in [
                    (filters.screened, "eBay · 98%+ feedback reported by BrickDiscounts"),
                    (filters.ebay_low, "At or below prior eBay low with estimated US shipping"),
                ]
                if active
            )
        )
    store_summary(cfg)
    limits = []
    if min_score:
        limits.append(f"Quality ≥ {min_score}")
    if min_confidence:
        limits.append(f"Confidence ≥ {min_confidence}")
    if min_stars:
        limits.append(f"Fan rating ≥ {min_stars:.1f} ★")
    if gid:
        limits.append("Watchlist · " + collection.groups(db).get(gid, "Removed"))
    if hide and not demo and collection.owned(db):
        limits.append("Owned sets hidden")
    if limits:
        st.text("   ·   ".join(limits))
    groups = finder.shortlist(quotes, cfg, filters, watched)
    if not groups:
        if not quotes and hidden:
            st.info("All available picks are hidden. Open Hidden to restore a set.")
        elif cfg.stores.excluded and all(m.offer.market in cfg.stores.excluded for m in quotes):
            st.info("All stores with offers are muted. Review Store preferences in Settings.")
        elif filters.allowance and finder.shortlist(
            quotes, cfg, replace(filters, allowance=D(0)), watched
        ):
            st.info(
                "No matches after allowing for missing charges. Lower the estimate or set it to zero to see reported prices."
            )
        elif filters.screened and filters.trusted:
            st.info(
                "A reported 98% minimum alone cannot verify your seller thresholds. Clear one of the seller filters to see more offers."
            )
        elif filters.ebay_low:
            st.info(
                "No matching eBay listing is at its prior low with enough history. Open an eBay listing’s details to check its history."
            )
        elif filters.tracked_low:
            st.info(
                "No matches at a tracked low. This requires observations on two separate dates in the last 30 days."
            )
        elif filters.delivered:
            st.info(
                "No matching sets have complete delivery costs. Turn off Delivered only to review reported prices."
            )
        elif filters.watchlist and not watched:
            st.info(
                "Your watchlist is empty. Turn off Watchlist and use the bookmark button to save a set."
            )
        else:
            st.info("No current discounts match. Reset the filters or refresh listings.")
        return

    if visit:
        groups = visit_filters(db, all_quotes, groups, visit, finder.ranking(cfg, sort))
        if not groups:
            return
    since = f" · Compared with {t.when(visit.stamp)}" if visit else ""
    summary, layout, export = st.columns([4, 1.4, 1], vertical_alignment="center")
    export.download_button(
        "CSV",
        finder.export_picks(groups, cfg, visit),
        file_name="lego-deals.csv",
        mime="text/csv",
        icon=":material/download:",
        help="Download the visible picks in this order. Blank charges are unknown.",
        on_click="ignore",
    )
    price_label = (
        "Estimated totals before tax"
        if any(g[0].allowance for g in groups)
        else "Known costs before tax"
    )
    summary.markdown(
        f"**{len(groups):,} {'set' if len(groups) == 1 else 'sets'}**{since} · {price_label}. Check missing charges and launch MSRP."
    )
    comparisons = finder.comparison_groups(groups, quotes, cfg, filters, watched)
    if table_view(layout, "deal_layout"):
        return deal_table(
            db, groups, comparisons, cfg, watched, visit, quotes=quotes, filters=filters, demo=demo
        )
    for offset in range(0, len(groups), 3):
        for col, visible, group in zip(
            st.columns(3), groups[offset : offset + 3], comparisons[offset : offset + 3]
        ):
            m = visible[0]
            n = m.item.number
            with col.container(border=True, key="setcard_" + n):
                finder_card(visible, cfg, photos, visit)
                with st.container(horizontal=True, vertical_alignment="center", gap="xxsmall"):
                    if m.offer.url:
                        st.link_button(
                            "Offer ↗",
                            m.offer.url,
                            key="offer_" + n,
                            type="primary",
                            width="stretch",
                        )
                    if st.button(
                        f"Compare ({len(group)})" if len(group) > 1 else "Details",
                        key="inspect_" + n,
                        width="stretch",
                    ):
                        open_pick(db, group, quotes, cfg, filters, demo, visit)
                    if not demo and st.button(
                        "", icon=":material/visibility_off:", help="Hide set", key="hide_pick_" + n
                    ):
                        hide_pick(m, lowest[n, finder.price_basis(m)])
                    if not demo and st.button(
                        "",
                        icon=":material/bookmark:" if n in watched else ":material/bookmark_add:",
                        disabled=n in watched,
                        help="Saved to Watchlist" if n in watched else "Add to Watchlist",
                        key="watch_pick_" + n,
                    ):
                        t.save_watch(db, n, None, None)
                        st.rerun()


def dashboard(db, items, cfg, entries, watched, demo):
    now = int(time())
    quotes = list(finder.offers(entries, now, cfg))
    if not demo:
        collection.annotate(db, quotes)
        if "find_sort" not in st.session_state:
            apply_search(finder.default_filters(db))
    hidden = {} if demo else finder.hidden_sets(db, quotes, now)
    allowance = cents(st.session_state.get("find_allowance", 0) or 0)
    visible = [
        m.with_allowance(cfg.stores.allowance_for(m.offer, allowance))
        for m in quotes
        if m.item.number not in hidden and m.offer.market not in cfg.stores.excluded
    ]
    estimated = any(m.allowance for m in visible)
    visible = [m for m in visible if m.display_savings > 0]
    header, *c = st.columns([1.55, 1, 1, 1.15], vertical_alignment="center")
    header.title("Deal finder")
    c[0].metric(
        "Est. discounted picks" if estimated else "Discounted picks",
        len({m.item.number for m in visible}),
    )
    c[1].metric(
        "Qualifying listings",
        sum(m.result.qualifies for m in quotes if m.offer.market not in cfg.stores.excluded),
    )
    c[2].metric(
        "Est. 30%+ off · 201+ pieces" if estimated else "30%+ off · 201+ pieces",
        len({m.item.number for m in visible if finder.meets_size_and_discount(m)}),
    )
    if not entries and not demo:
        if hidden:
            hidden_controls(st, db, items, hidden)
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
    views, library, manager = st.columns([3, 1.25, 1])
    view = (
        views.segmented_control(
            "Results",
            ["Top picks", "Best deals", "Review queue", "All listings"],
            default="Top picks",
            label_visibility="collapsed",
        )
        or "Top picks"
    )
    if view == "Top picks":
        if not demo:
            hidden_controls(manager, db, items, hidden)
        finder.attach_history(db, quotes, now)
        show_finder(db, quotes, cfg, watched, demo, library, hidden)
        return
    if view == "Best deals" and not any(e[2].qualifies for e in entries):
        st.info(
            "No offers have cleared all checks. Open Top picks to compare reported prices, then verify shipping, seller feedback and launch MSRP."
        )
        return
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
            cond = st.multiselect(
                "Condition", ["Sealed", "Unconfirmed new", "Complete used", "Unknown"]
            )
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
        "Highest deal quality": lambda e: -e[2].score,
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
            and t.advertised_condition(o, e[4]) not in cond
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
            show_result(*e, cfg)


def import_reddit_post(db, items, cfg):
    with st.expander("Import an r/legodeal post"):
        st.caption(
            "Paste a recent [r/legodeal](https://www.reddit.com/r/legodeal/new/) title with one set number and one US sale price. Manual reports expire in 24 hours and never trigger alerts."
        )
        with st.form("reddit-post"):
            title = st.text_input("Reddit post title", max_chars=300)
            url = st.text_input("Reddit post URL", max_chars=1024)
            if st.form_submit_button("Import post", disabled=not cfg.zip_code):
                number = t.save_reddit_report(db, items, title, url, cfg.zip_code, int(time()))
                if number:
                    st.success(f"Saved a reported price for {number} {items[number].name}.")
                else:
                    st.warning(
                        "Use a full reddit.com/r/legodeal/comments/ link and a single catalog set priced below retail. Local, used and conditional deals are excluded."
                    )


def explore(db, items, cfg, demo):
    basis = st.radio(
        "Compare against US retail",
        ["Known cost", "Item price", "Delivered total"],
        horizontal=True,
    )
    delivered = basis == "Delivered total"
    if delivered:
        st.caption(
            "Includes known shipping and mandatory fees before tax. Quotes with missing charges are excluded."
        )
    elif basis == "Known cost":
        st.caption(
            "Includes reported shipping, US shipping estimates and known fees. Check the final cost at checkout."
        )
    else:
        st.caption(
            "Reported prices may include shipping. Choose Delivered total to require a complete checkout quote."
        )
    within = st.checkbox(
        "Within my discount thresholds before unknown charges",
        help="Checks both the dollar and percentage thresholds. Confirm shipping, seller feedback and launch price before buying.",
    )
    theme, price, pct, minimum = st.columns([2, 1, 1, 1])
    themes = theme.multiselect("Theme", sorted({i.theme for i in items.values()}))
    budget = price.number_input("Max price ($)", 0.01, value=None)
    percent = pct.number_input("Minimum off (%)", 0, 100, value=0)
    pieces = minimum.number_input("Min pieces", 0, value=0)
    if not demo:
        import_reddit_post(db, items, cfg)
    now = int(time())
    entries = t.listings(db, cfg, now)
    with st.expander("More filters"):
        a, b, c = st.columns(3)
        years = a.multiselect(
            "Release year", sorted({i.year for i in items.values()}, reverse=True)
        )
        max_pieces = a.number_input("Max pieces", 1, value=None)
        age = a.number_input("Builder age", 1, 99, value=None)
        markets = b.multiselect("Store", get_args(Market))
        providers = b.multiselect(
            "Price source",
            sorted(
                {
                    t.price_source(o, origin)
                    for _, o, _, _, origin, _ in t.current_quotes(entries, now)
                }
            ),
        )
        conditions = b.multiselect(
            "Condition",
            ["Sealed", "Unconfirmed new", "Complete used"],
            default=["Sealed", "Unconfirmed new"],
        )
        saved = b.number_input("Minimum savings ($)", 0, value=0)
        score = c.number_input("Minimum deal quality", 0, 100, value=0)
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
        use_known_cost=basis == "Known cost",
        percent=percent,
        budget=D(str(budget)) if budget is not None else None,
        savings=saved,
        markets=markets,
        providers=providers,
        conditions=conditions,
        free_shipping=free,
        qualified=qualified,
        min_score=score,
        pricing=cfg if within else None,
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
            "Room for fees": float(cfg.allowance(m.item.msrp, m.offer.known_cost))
            if m.offer.total is None
            else None,
            "Seller": m.offer.seller or None,
            "Feedback count": m.offer.feedback_count,
            "US ship. estimate": float(m.offer.us_shipping)
            if m.offer.us_shipping is not None
            else None,
            **(
                {"Item price": float(m.offer.price)}
                if basis == "Known cost"
                else {"Known cost": float(m.offer.known_cost)}
            ),
            "Fan stars": fan_label(m.item),
            "Seller reliability": m.result.reliability,
            "US retail": float(m.item.msrp),
            "MSRP": "Verified" if m.item.verified else "Verify",
            "Store": m.offer.market,
            "Source": t.price_source(m.offer, m.origin),
            "Offer": m.offer.url or None,
            "Pieces": m.item.pieces,
            "Year": m.item.year,
            "Age": m.item.min_age,
            "Condition": t.advertised_condition(m.offer, m.origin),
            "Deal quality": m.result.score,
            "Purchase confidence": m.result.confidence_score,
            "Status": m.result.grade,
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
                for name in (
                    basis,
                    "Save",
                    "US retail",
                    "Room for fees",
                    "Known cost",
                    "Item price",
                    "US ship. estimate",
                )
            },
            "Off": st.column_config.NumberColumn(format="%.1f%%"),
            "Offer": st.column_config.LinkColumn(display_text="Open"),
        },
    )
    n = st.selectbox(
        "Inspect a match", [m.item.number for m in matches], format_func=lambda x: label(items, x)
    )
    match = next(m for m in matches if m.item.number == n)
    if match.offer.total is None:
        st.write(shipping_note(match.item, match.offer.known_cost, cfg))
    if match.result.reasons:
        st.caption(" · ".join(match.result.reasons))
    st.button("Compare stores", on_click=open_comparison, args=(n,))
    if not demo:
        st.button("Verify this listing", on_click=start_verification, args=(n, match.offer))
        watch_editor(db, n, t.watchlist(db).get(n), t.item_targets(db).get(n))


def start_verification(number, offer):
    st.session_state["navigation"] = "Check a listing"
    st.session_state["check_set"] = number
    st.session_state["candidate"] = (number, offer)


def checker(db, items, cfg):
    st.write(
        "Paste a listing link and enter the quoted amounts for your ZIP. Leave unknown costs blank. Enter zero for confirmed free shipping or no fees."
    )
    n = st.selectbox("Set", list(items), format_func=lambda x: label(items, x), key="check_set")
    candidate_number, prior = st.session_state.get("candidate", (None, None))
    if n != candidate_number:
        prior = None
        st.session_state.pop("candidate", None)
    if prior:
        st.caption(
            "Confirm the report at the store. Use the actual listing title and direct listing URL in the form."
        )
        if prior.url:
            st.link_button("Open reported offer", prior.url)
        if prior.feedback_count is not None:
            st.caption(
                f"Brick Owl reports {prior.feedback_count:,} feedback entries. Check the positive rating and recent comments separately."
            )
        if st.button("Clear reported offer"):
            del st.session_state["candidate"]
            st.rerun()
    item = items[n]
    search_links(item)
    comparison_links(item)
    if not item.verified:
        with st.expander("Confirm original US MSRP"):
            st.write(
                "Check the original US launch price against a dated source. Saving updates this set for future comparisons."
            )
            if item.source.startswith("https://"):
                st.link_button("Catalog reference", item.source)
            with st.form("verify-" + n):
                msrp = st.number_input("Original US price ($)", 0.01, value=float(item.msrp))
                reference = st.text_input("Launch price source (https://)")
                confirmed = st.checkbox("I verified the original US price for this exact set")
                if st.form_submit_button("Save verified MSRP"):
                    if not confirmed or not re.fullmatch(
                        r"https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/\S*)?", reference.strip()
                    ):
                        st.error("Confirm the price and include the source URL.")
                    else:
                        verified = Set.model_validate(
                            item.model_dump()
                            | {"verified": True, "msrp": msrp, "source": reference.strip()}
                        )
                        with db:
                            t.save_item(db, verified)
                        st.rerun()
    st.caption(
        shipping_note(item, prior.known_cost, cfg)
        if prior
        else f"Delivered price ceiling {money(cfg.ceiling(item.msrp))}"
    )
    if prior and prior.us_shipping is not None:
        st.caption(
            f"The reported price includes {money(prior.us_shipping)} estimated US shipping. Enter the actual shipping quote and fees below."
        )
    with st.form("quote-" + n + (t.manual_id(prior.market, prior.url) if prior else "")):
        title = st.text_input("Listing title exactly as advertised")
        url = st.text_input(
            "Listing URL (https://)",
            value=prior.url if prior and prior.us_shipping is not None else "",
        )
        a, b, c = st.columns(3)
        markets = get_args(Market)
        market = a.selectbox(
            "Marketplace", markets, index=markets.index(prior.market) if prior else 0
        )
        condition = b.selectbox("Advertised condition", ["Sealed", "Complete used", "Unknown"])
        seller = c.text_input("Seller name", value=prior.seller if prior else "")
        price = a.number_input("Price ($)", 0.01, value=float(prior.price) if prior else None)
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
                f"Quality {result.score}/100 · Confidence {result.confidence_score}/100"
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
        "Fan rating": lambda i: i.stars,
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
    if order in ("Recommended age", "Fan rating"):
        unknown = [i for i in filt if orders[order](i) is None]
        filt = [i for i in filt if orders[order](i) is not None]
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
                "Fan stars": fan_label(v),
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
    rating_details(i, demo)
    if i.source.startswith("https://"):
        st.link_button("View price source", i.source)
    search_links(i)
    comparison_links(i)
    if demo:
        return
    st.button("Compare stores", on_click=open_comparison, args=(n,))
    with st.expander("My collection"):
        personal.ownership_editor(db, n, "browse")
    watch_editor(db, n, watched.get(n), t.item_targets(db).get(n))


def watch_status(check):
    if not check:
        return "No recent offer"
    if check.matches:
        return "Matches now"
    if check.blockers or check.price_conflict:
        return "Check rules"
    return "Price drop needed"


def show_watchlist(db, items, cfg, watched):
    store_summary(cfg)
    selected = personal.manage_lists(db, items, cfg.alerts)
    if selected is not None:
        watched = {n: v for n, v in watched.items() if n in selected}
        if not watched:
            st.info("Add sets in Edit watchlist.")
            return
    if not watched:
        st.info("Save a set with the bookmark on a deal card or add a price target in Browse sets.")
        return
    item_goals = t.item_targets(db)
    now = int(time())
    checks = t.watch_progress(
        t.listings(db, cfg, now), watched, item_goals, now, cfg.alerts, stores=cfg.stores
    )
    blockers = t.personal_blockers(db, cfg.alerts)
    for n, check in checks.items():
        if extra := blockers(n):
            checks[n] = replace(check, blockers=check.blockers + extra)
    labels = {n: watch_status(checks.get(n)) for n in watched}
    modes = ["All", "Matches now", "Price drop needed", "Check rules", "No recent offer"]
    counts = {mode: list(labels.values()).count(mode) for mode in modes}
    counts["All"] = len(watched)
    mode = (
        st.segmented_control(
            "Watchlist status",
            modes,
            default="All",
            format_func=lambda choice: f"{choice} ({counts[choice]})",
            label_visibility="collapsed",
        )
        or "All"
    )
    st.caption(
        "Current matches come first, then the smallest price drops needed under your alert rules. Missing charges stay unknown. Viewing this page never sends or resets an alert."
    )
    numbers = [n for n in watched if mode == "All" or labels[n] == mode]
    if not numbers:
        st.info("No watched sets in this group. Choose All to see the full watchlist.")
        return
    numbers.sort(
        key=lambda n: (modes.index(labels[n]), checks[n].priority if n in checks else (), n)
    )
    for n in numbers:
        item = items[n]
        check = checks.get(n)
        with st.container(border=True):
            details, price, actions = st.columns([2.2, 1.6, 1], vertical_alignment="center")
            with details:
                st.markdown(f"**{label(items, n)}**")
                st.caption(f"{item.theme} · {item.pieces:,} pieces · {fan_label(item)}")
                if check:
                    o = check.offer
                    st.text(
                        f"{o.market} · {t.advertised_condition(o, check.origin)} · {t.when(check.seen)}"
                    )
                    st.caption(
                        f"Quality {check.result.score}/100 · Confidence {check.result.confidence_score}/100 · Seller {check.result.reliability}"
                    )
            with price:
                if check:
                    basis = (
                        "delivered"
                        if o.total is not None
                        else (
                            "incl. US shipping est." if o.us_shipping is not None else "known cost"
                        )
                    )
                    st.markdown(f"**{money(o.known_cost)}** {basis}")
                    if check.extra:
                        st.caption(
                            f"Alert cost {money(check.estimated_cost)} with {money(check.extra)} extra for missing charges."
                        )
                    if check.matches:
                        st.success("Matches now")
                    elif check.blockers or check.price_conflict:
                        st.caption(
                            " · ".join(filter(None, (*check.blockers, check.price_conflict)))
                        )
                    else:
                        st.text(f"Needs a {money(check.gap)} price drop")
                    if check.limit:
                        st.caption(
                            f"{check.basis.title()} target {money(check.limit)}"
                            + (f" · Item {money(o.price)}" if check.basis == "item" else "")
                        )
                    if o.total is None:
                        st.caption("Confirm missing charges at checkout.")
                else:
                    st.caption("No recent live offer passed the basic listing and seller checks.")
            with actions:
                if check and check.offer.url:
                    st.link_button(
                        "Open offer", check.offer.url, key="watch_offer_" + n, width="stretch"
                    )
                st.button(
                    "Compare stores",
                    key="compare" + n,
                    on_click=open_comparison,
                    args=(n,),
                    width="stretch",
                )
            with st.expander("Edit targets and search stores"):
                watch_editor(db, n, watched[n], item_goals.get(n))
                search_links(item)
                if st.button("Remove from watchlist", key=n):
                    t.remove_watch(db, n)
                    st.rerun()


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
    ids = personal.membership_editor(db, n)
    rules = t.settings(db).alerts
    st.caption(
        f"Alerts require {rules.min_pieces}+ pieces and at least {rules.min_off:g}% off. "
        "Either target can match, subject to your smart alert rules. Item targets exclude shipping and fees."
    )
    if st.button("Save to watchlist", type="primary", key="save_watch" + n):
        t.save_watch(db, n, target, item_target)
        collection.assign(db, n, ids)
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
    rating_details(item, demo)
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
    quotes = t.store_quotes(db, cfg, n, now)
    lots = {
        o.id: o for _, o, _, _, origin, _ in quotes if origin == "Live" and o.market == "Brick Owl"
    }
    if not demo and lots:
        with st.expander("Brick Owl shipping"):
            lot = st.selectbox(
                "Brick Owl seller and lot",
                sorted(lots, key=lambda lot: lots[lot].price),
                format_func=lambda lot: f"{lots[lot].seller} · {money(lots[lot].price)} · #{lot}",
                key="owl_lot_" + n,
            )
            owl_editor(item, lots[lot], cfg)
    for _, offer, result, _, origin, seen in quotes:
        rows.append(
            {
                "Store": offer.market,
                "Seller": offer.seller or "Check store",
                "Feedback count": offer.feedback_count,
                "Item": float(offer.price),
                "Shipping": float(offer.shipping) if offer.shipping is not None else None,
                "US ship. estimate": float(offer.us_shipping)
                if offer.us_shipping is not None
                else None,
                "Known cost": float(offer.known_cost),
                "Fees": float(offer.fees) if offer.fees is not None else None,
                "Delivered": float(offer.total) if offer.total is not None else None,
                "Source": t.price_source(offer, origin),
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
                    for k in (
                        "Item",
                        "Shipping",
                        "US ship. estimate",
                        "Known cost",
                        "Fees",
                        "Delivered",
                    )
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
        "Comparison sites may include shipping in reported prices. Reports and saved quotes expire after 24 hours. Direct marketplace listings expire after five hours."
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
    cond = st.radio(
        "Condition history", ["Sealed", "Unconfirmed new", "Complete used"], horizontal=True
    )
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


def alert_controls(db, cfg):
    rules = cfg.alerts
    store_summary(cfg)
    st.write(f"**{rules.min_pieces}+ pieces · {rules.min_off:g}% off or more**")
    st.caption(
        "Only new qualifying matches and configured price changes trigger notifications. Existing watch targets can narrow the rules further."
    )
    preview = False
    with st.expander("Smart alert rules"), st.form("alert_rules"):
        a, b, c = st.columns(3)
        pieces = a.number_input("Minimum pieces", 1, value=rules.min_pieces)
        percent = b.number_input("Minimum off (%)", 0.0, 100.0, float(rules.min_off))
        savings = c.number_input("Minimum savings ($)", 0.0, value=float(rules.savings))
        score = a.number_input("Minimum deal quality", 0, 100, rules.min_score)
        stars = b.number_input("Minimum fan stars", 0.0, 5.0, float(rules.min_stars), step=0.1)
        repeat = c.number_input(
            "Repeat after drop (%)", 0.1, 100.0, float(rules.repeat_drop), step=0.5
        )
        allowance = b.number_input(
            "Alert allowance ($)",
            0.0,
            999999.99,
            float(rules.allowance),
            step=1.0,
            help="Reserve this amount for uncertain shipping and fees before testing the discount and savings. Included US shipping estimates count toward it. Confirmed totals stay unchanged.",
        )
        confidence = a.number_input("Minimum purchase confidence", 0, 100, rules.min_confidence)
        skip_owned = b.checkbox("Skip owned sets", rules.skip_owned)
        recommended = c.checkbox(
            "Recommended sets only",
            rules.recommended_only,
            help="Limit alerts to your full recommendation pool, including subjects from pending sets. Favorites affect order. Dismissed and owned sets are excluded. Your other alert rules still apply.",
        )
        gid = personal.group_selector(
            db, "Limit alerts to a watchlist", "alert_group", rules.group_id
        )
        watched = a.checkbox("Watchlist only", rules.watched_only)
        delivered = b.checkbox("Delivered prices only", rules.delivered_only)
        reliable = c.checkbox("Seller meets my minimums", rules.reliable_only)
        ebay_low = c.checkbox(
            "At or below prior eBay low",
            rules.ebay_low_only,
            help="Only eBay reports with a US shipping estimate and at least 14 daily observations can match.",
        )
        qualified = a.checkbox("Best deals only", rules.qualified_only)
        sellers = b.checkbox("Lower price from a different seller", rules.seller_changes)
        st.caption(
            "Zero stars includes unrated sets. Best deals requires verified launch MSRP, an eligible seller and a complete checkout price. Different-seller alerts apply to general catalog matches."
        )
        with st.container(horizontal=True):
            save = st.form_submit_button("Save alert rules", type="primary")
            preview = st.form_submit_button("Preview without saving")
        if save or preview:
            updated = AlertRules(
                allowance=cents(allowance),
                min_pieces=pieces,
                min_off=percent,
                savings=savings,
                min_score=score,
                min_confidence=confidence,
                skip_owned=skip_owned,
                recommended_only=recommended,
                group_id=gid,
                min_stars=stars,
                repeat_drop=repeat,
                watched_only=watched,
                delivered_only=delivered,
                reliable_only=reliable,
                ebay_low_only=ebay_low,
                qualified_only=qualified,
                seller_changes=sellers,
            )
            if save:
                t.save_config(db, cfg.model_copy(update={"alerts": updated}))
                st.rerun()
    now = int(time())
    matches = t.alert_preview(db, cfg, now)
    if preview:
        baseline = {i.number for i, _, _ in matches}
        rules = updated
        matches = t.alert_preview(db, cfg.model_copy(update={"alerts": rules}), now)
        proposed = {i.number for i, _, _ in matches}
        st.info(
            f"Preview only · {len(proposed)} matching sets vs {len(baseline)} saved · {len(proposed - baseline)} added · {len(baseline - proposed)} removed. Your saved alert rules are unchanged."
        )
    if rules.allowance:
        st.caption(
            f"Reserving {money(rules.allowance)} for uncertain charges, including any US shipping estimate. A delivered target still requires confirmed costs."
        )
    if rules.recommended_only:
        st.caption(
            "Alerts are limited to your recommendations. Add sets in My collection to change what matches."
        )
    title = "Preview matches" if preview else "Current matches"
    with st.expander(f"{title} · {len(matches):,} offers", expanded=preview):
        st.caption(
            "Recent quotes include previously alerted deals. Only fresh checks can send notifications. Alert cost includes the allowance for unknown charges when configured."
        )
        if matches:
            st.dataframe(
                [
                    {
                        "Set": f"{i.number} · {i.name}",
                        "Store": o.market,
                        "Known cost": float(o.known_cost),
                        "Alert cost": float(o.known_cost + cfg.stores.extra(o, rules.allowance)),
                        "Room left": float(
                            t.alert_ceiling(i, rules)
                            - o.known_cost
                            - cfg.stores.extra(o, rules.allowance)
                        ),
                        "Delivery": "Confirmed"
                        if o.total is not None
                        else ("US estimate" if o.us_shipping is not None else "Check charges"),
                        "Deal quality": r.score,
                        "Purchase confidence": r.confidence_score,
                        "Fan stars": fan_label(i),
                        "Seller": r.reliability,
                        "Offer": o.url,
                    }
                    for i, o, r in matches
                ],
                hide_index=True,
                width="stretch",
                column_config={
                    "Known cost": st.column_config.NumberColumn(format="$%.2f"),
                    "Alert cost": st.column_config.NumberColumn(format="$%.2f"),
                    "Room left": st.column_config.NumberColumn(
                        format="$%.2f",
                        help="Remaining room under the discount and dollar savings limits, before individual watch targets.",
                    ),
                    "Offer": st.column_config.LinkColumn(display_text="Open"),
                },
            )
        else:
            st.caption(
                "No recent offers match. Check whether your rules require ratings or delivered totals that the stores haven’t supplied."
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


def store_summary(cfg):
    parts = []
    if cfg.stores.excluded:
        parts.append("Muted stores · " + ", ".join(cfg.stores.excluded))
    overrides = [
        f"{market} {money(value)}"
        for market, value in cfg.stores.allowances.items()
        if market not in cfg.stores.excluded
    ]
    if cfg.stores.owl_shipping_percent and "Brick Owl" not in cfg.stores.excluded:
        parts.append(
            f"Brick Owl shipping estimate · {cfg.stores.owl_shipping_percent}% when unknown"
        )
    if overrides:
        parts.append("Custom allowances · " + ", ".join(overrides))
    if parts:
        st.caption("   |   ".join(parts) + "   ·   Edit in Settings → Store preferences")


def store_preview(db, cfg, now):
    quotes = list(finder.offers(t.listings(db, cfg, now), now, cfg))
    collection.annotate(db, quotes)
    finder.attach_history(db, quotes, now)
    hidden = finder.hidden_sets(db, quotes, now, persist=False)
    groups = finder.shortlist(
        [m for m in quotes if m.item.number not in hidden],
        cfg,
        finder.default_filters(db),
        t.watchlist(db),
    )
    alerts = t.alert_preview(db, cfg, now)
    return {g[0].item.number: g[0] for g in groups}, {item.number for item, _, _ in alerts}


def store_preferences(db, cfg):
    with st.expander("Store preferences"):
        st.caption(
            "Mute a store in Top picks, For you, Watchlist and alerts. Explore discounts and Compare stores still show its prices."
        )
        markets = sorted(get_args(Market))
        muted = st.multiselect(
            "Muted stores", markets, default=cfg.stores.excluded, key="muted_stores"
        )
        custom = st.multiselect(
            "Stores with custom shipping and fee allowances",
            markets,
            default=list(cfg.stores.allowances),
            key="store_allowances",
        )
        st.caption(
            "These amounts replace the general estimate for that store in both deal grids and alerts. An explicit $0 keeps reported costs. Confirmed totals never change. Remove a store from the custom list to use the general estimate again."
        )
        amounts = {}
        if custom:
            cols = st.columns(min(3, len(custom)))
            for i, market in enumerate(custom):
                amounts[market] = cents(
                    cols[i % len(cols)].number_input(
                        f"{market} allowance ($)",
                        0.0,
                        999999.99,
                        value=float(cfg.stores.allowances.get(market, 0)),
                        step=1.0,
                        key="custom_shipping_" + market,
                    )
                )
        owl_percent = st.number_input(
            "Brick Owl shipping estimate (%)",
            0,
            200,
            value=cfg.stores.owl_shipping_percent,
            key="owl_percent",
            help="Enter 50 to budget $15 shipping for a $30 item. Use 0 to disable.",
        )
        st.caption(
            "For unknown Brick Owl shipping, deals and alerts use the larger of the percentage estimate and the fixed allowance. "
            "Saving actual shipping stops the percentage estimate. A fixed allowance can still cover unknown fees."
        )
        updated = cfg.model_copy(
            update={
                "stores": StorePreferences(
                    excluded=muted, allowances=amounts, owl_shipping_percent=owl_percent
                )
            }
        )
        with st.container(horizontal=True):
            if st.button("Save store preferences", type="primary"):
                t.save_config(db, updated)
                st.session_state.stores_saved = True
                st.rerun()
            preview = st.button("Preview store changes")
        if st.session_state.pop("stores_saved", False):
            st.success("Store preferences saved.")
        if preview:
            now = int(time())
            before, old_alerts = store_preview(db, cfg, now)
            after, new_alerts = store_preview(db, updated, now)
            switched = [
                n
                for n, m in after.items()
                if n in before and before[n].offer.market != m.offer.market
            ]
            st.info(
                f"Preview only · Startup results {len(before)} → {len(after)} sets · {len(switched)} changed stores · Alert matches {len(old_alerts)} → {len(new_alerts)} sets"
            )
            changes = []
            for n in sorted(set(before) | set(after)):
                left, right = before.get(n), after.get(n)
                if (
                    left
                    and right
                    and left.offer.market == right.offer.market
                    and left.display_cost == right.display_cost
                ):
                    continue
                changes.append(
                    {
                        "Set": f"{n} · {(right or left).item.name}",
                        "Current store": left.offer.market if left else "—",
                        "Current price": float(left.display_cost) if left else None,
                        "Proposed store": right.offer.market if right else "—",
                        "Proposed price": float(right.display_cost) if right else None,
                    }
                )
            if changes:
                st.dataframe(
                    changes,
                    width="stretch",
                    hide_index=True,
                    column_config={
                        k: st.column_config.NumberColumn(format="$%.2f")
                        for k in ("Current price", "Proposed price")
                    },
                )
            st.caption(
                "Startup picks use saved filters and estimates. Alert counts use your saved rules. Prices are before tax. No alerts were sent."
            )


def configure(db, cfg, items):
    st.caption(
        "Credentials are loaded from the project's .env. Restart after changing keys. Connected status requires a successful refresh."
    )
    for name, keys in sources.KEYS.items():
        if not keys:
            purpose = "Public fan ratings" if name == "Brick Insights" else "Public US deals"
            st.text(name + "  •  " + purpose)
            continue
        if name == "BrickEconomy" and not sources.ready(name):
            st.text(
                "BrickEconomy  •  Optional Premium plan. Confirm MSRP in Check a listing for free."
            )
            continue
        if name == "eBay" and sources.ebay_sandbox():
            st.text(
                "eBay  •  Sandbox keys detected. BrickFact and BrickDiscounts can report offers. Direct search requires production keys."
            )
            continue
        st.text(
            name
            + "  •  "
            + ("Keys present" if sources.ready(name) else "Add " + " and ".join(keys))
        )
    st.caption("API setup guides")
    st.markdown(
        "[BrickPicker retail API](https://brickpicker.com/developers/api) · "
        "[Reddit API access](https://support.reddithelp.com/hc/en-us/articles/14945211791892-Reddit-Data-API-Wiki) · "
        "[r/legodeal](https://www.reddit.com/r/legodeal/new/)"
    )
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
                        alerts=cfg.alerts,
                        stores=cfg.stores,
                        positive=pos,
                        feedback=score,
                        themes=themes,
                        used=used,
                        tiers=tiers,
                    ),
                )
                st.rerun()

    store_preferences(db, cfg)
    with st.expander(
        f"Fan ratings · {sum(bool(i.stars) for i in items.values()):,} of {len(items):,} sets rated"
    ):
        st.caption(
            "Each full scan checks one catalog year and up to four sets on Brick Insights. This button checks up to ten years and twelve sets due for an update. Large catalog updates can take several minutes."
        )
        if st.button("Refresh fan ratings"):
            with (
                st.spinner("Checking fan scores…"),
                httpx.Client(
                    timeout=20, headers={"User-Agent": "PersonalLEGODealFinder/1.0"}
                ) as client,
            ):
                report = ratings.refresh(
                    db,
                    client,
                    sorted(items.values(), key=lambda i: (bool(i.stars), -i.year)),
                    int(time()),
                    year_limit=10,
                    review_limit=12,
                )
            st.session_state["fan_status"] = report
            st.rerun()
        for site, info in st.session_state.pop("fan_status", {}).items():
            st.caption(f"{site} · {info}")


def personal_deals(db, quotes, cfg, watched, suggestions, use_startup, budget, now):
    store_summary(cfg)
    filters = finder.default_filters(db) if use_startup else finder.Filters()
    a, b, c = st.columns([2, 1.5, 2])
    order = a.selectbox(
        "Rank recommendations",
        [
            "Best mix",
            "Most similar",
            "Deal quality",
            "Purchase confidence",
            "Lowest price",
            "Biggest discount",
            "Fan rating",
            "Most saved",
        ],
        key="rec_sort",
        help="Best mix gives each interest a turn. Within each interest, similarity counts for 45%, deal quality 35% and purchase confidence 20%.",
    )
    extra = b.number_input(
        "Missing charges ($)",
        min_value=0.0,
        value=float(filters.allowance),
        step=1.0,
        help="Estimate the total shipping and fees still uncertain. Any included US shipping estimate is credited. Fully quoted offers stay unchanged.",
        key="rec_allow_" + str(use_startup),
    )
    lists = collection.groups(db)
    destination = c.selectbox(
        "Save watches to",
        [None, *lists],
        format_func=lambda i: lists[i] if i else "All watched sets",
        key="rec_destination",
        help="Create named lists in Watchlist. Existing targets and other lists are preserved.",
    )
    if budget is not None:
        filters = replace(filters, budget=min(D(str(budget)), filters.budget or D(str(budget))))
    if order in finder.SORTS:
        filters = replace(filters, sort=order)
    filters = replace(filters, allowance=cents(extra))
    if use_startup:
        st.caption(
            f"Startup minimums · {filters.percent}% off · Quality {filters.min_score}/100"
            + (f" · Confidence {filters.min_confidence}/100" if filters.min_confidence else "")
            + (f" · {filters.min_stars:g} stars" if filters.min_stars else "")
            + ". Other saved limits still apply."
        )
    collection.annotate(db, quotes)
    finder.attach_history(db, quotes, now)
    by_number = {s.number: s for s in suggestions}
    groups = finder.shortlist(
        [m for m in quotes if m.item.number in by_number], cfg, filters, watched
    )
    if not groups:
        st.info(
            "No discounts match these settings. Try Full catalog, a different interest or a lower estimate."
        )
        return
    visit = current_visit(db, quotes)
    groups = visit_filters(
        db, quotes, groups, visit, finder.ranking(cfg, filters.sort), prefix="rec_"
    )
    if not groups:
        return
    if not (
        st.session_state.get("rec_changes") == "Price drops"
        and st.session_state.get("rec_drop_sort") in ("Largest $ drop", "Largest % drop")
    ):
        groups = finder.personal_order(groups, by_number, order)
    comparisons = finder.comparison_groups(groups, quotes, cfg, filters, watched)
    summary, layout, export = st.columns([4, 1.4, 1])
    summary.caption(
        f"{len(groups):,} matches · Compared with {t.when(visit.stamp)} · Pre-tax limits use the discount and dollar savings in Alerts. Confirm seller and missing charges."
    )
    export.download_button(
        "CSV",
        finder.export_picks(groups, cfg, visit),
        file_name="recommended-deals.csv",
        mime="text/csv",
        on_click="ignore",
        icon=":material/download:",
    )
    if table_view(layout, "personal_layout"):
        return deal_table(
            db,
            groups,
            comparisons,
            cfg,
            watched,
            visit,
            quotes=quotes,
            filters=filters,
            reasons=by_number,
            destination=destination,
        )
    photos = st.checkbox("Show set photos", True, key="rec_photos")
    for offset in range(0, len(groups), 3):
        for col, group, comparison in zip(
            st.columns(3), groups[offset : offset + 3], comparisons[offset : offset + 3]
        ):
            m = group[0]
            n = m.item.number
            saved = n in watched if destination is None else destination in m.list_ids
            with col.container(border=True):
                finder_card(group, cfg, photos, visit)
                st.caption(by_number[n].reason)
                if m.offer.total is None:
                    st.caption(price_margin(m, cfg.alerts))
                with st.container(horizontal=True, gap="xsmall"):
                    if m.offer.url:
                        st.link_button("Offer ↗", m.offer.url, key="rec_offer" + n)
                    if st.button("Details", key="rec_detail" + n):
                        open_pick(db, comparison, quotes, cfg, filters, False, visit)
                    if st.button(
                        "Saved" if saved else "Watch", key="rec_watch" + n, disabled=saved
                    ):
                        collection.add_watch(db, n, destination)
                        st.rerun()
                    if st.button(
                        "", icon=":material/thumb_down:", help="Not for me", key="dismiss" + n
                    ):
                        collection.dismiss(db, n)
                        st.rerun()


def price_margin(m, rules):
    limit = t.alert_ceiling(m.item, rules)
    difference = limit - m.display_cost
    label = "estimated" if m.allowance or m.offer.us_shipping is not None else "known"
    if difference < 0:
        return f"The {label} price is {money(-difference)} above your {money(limit)} pre-tax limit."
    if difference == 0:
        return f"At your {money(limit)} pre-tax limit. Any extra charge exceeds it."
    return f"Up to {money(difference)} more in charges before exceeding your {money(limit)} pre-tax limit."


def for_you(db, items, cfg, watched):
    profile = collection.owned(db)
    pending = collection.pending(db)
    if not profile and not pending:
        st.info("Add your first set to get suggestions based on what you build.")
        st.button("Add owned sets", on_click=personal.navigate, args=("My collection",))
        return
    st.caption(
        "Suggestions use your sets, favorites, themes, subjects, piece counts and retail prices. A close match describes your interests. Check the price and seller separately."
    )
    if pending:
        st.button(
            f"Confirm set numbers in My collection ({len(pending)})",
            on_click=personal.navigate,
            args=("My collection",),
        )
    dismissed = collection.dismissed(db)
    if dismissed:
        with st.expander(f"Not for me · {len(dismissed)}"):
            n = st.selectbox(
                "Restore a suggestion", sorted(dismissed), format_func=lambda n: label(items, n)
            )
            if st.button("Restore suggestion"):
                collection.dismiss(db, n, False)
                st.rerun()
    a, b, c = st.columns([2, 2, 1])
    if "rec_seeds" in st.session_state:
        st.session_state.rec_seeds = [
            n for n in st.session_state.rec_seeds if n in profile or n in pending
        ]
    if st.session_state.get(
        "rec_destination"
    ) and st.session_state.rec_destination not in collection.groups(db):
        st.session_state.pop("rec_destination")
    seeds = a.multiselect(
        "More like",
        [*profile, *pending],
        key="rec_seeds",
        format_func=lambda n: label(items, n) if n in profile else f"{n} · pending",
        placeholder="All interests",
    )
    mode = b.selectbox(
        "Show", ["Discounted sets", "Matches my startup filters", "Full catalog"], key="rec_mode"
    )
    budget = c.number_input(
        "Max retail ($)" if mode == "Full catalog" else "Max price ($)",
        0.01,
        value=None,
        placeholder="Any",
        key="rec_retail_budget" if mode == "Full catalog" else "rec_budget",
    )
    hide_watch = st.checkbox("Skip sets already watched", key="rec_skip_watch")
    now = int(time())
    quotes = list(finder.offers(t.listings(db, cfg, now), now, cfg))
    hidden = finder.hidden_sets(db, quotes, now)
    excluded = set(hidden)
    if hide_watch:
        excluded.update(watched)
    suggestions = collection.suggestions(db, items, seeds=seeds, exclude=excluded)
    if mode == "Full catalog":
        matches = [
            s for s in suggestions if budget is None or items[s.number].msrp <= D(str(budget))
        ]
        if matches:
            st.caption(
                f"{len(matches):,} suggestions ranked by similarity. Catalog retail prices may differ from current offers."
            )
            st.dataframe(
                [
                    {
                        "Set": label(items, s.number),
                        "Theme": items[s.number].theme,
                        "Pieces": items[s.number].pieces,
                        "Retail": float(items[s.number].msrp),
                        "Rating": fan_label(items[s.number]),
                        "Why": s.reason,
                    }
                    for s in matches
                ],
                hide_index=True,
                width="stretch",
                column_config={"Retail": st.column_config.NumberColumn(format="$%.2f")},
            )
            n = st.selectbox(
                "Explore a suggestion",
                [s.number for s in matches],
                format_func=lambda n: label(items, n),
            )
            st.caption(next(s.reason for s in matches if s.number == n))
            st.button("Compare stores", on_click=open_comparison, args=(n,))
            watch_editor(db, n, watched.get(n), t.item_targets(db).get(n))
            if st.button("Not for me"):
                collection.dismiss(db, n)
                st.rerun()
            return
    else:
        return personal_deals(
            db, quotes, cfg, watched, suggestions, mode == "Matches my startup filters", budget, now
        )
    st.info("No matches here. Try Full catalog, clear the price limit or select other owned sets.")


def main():
    with st.sidebar:
        st.markdown("### 🧱 LEGO Deal Finder")
        demo = st.toggle("Explore demo", key="demo", on_change=reset_finder)
        choices = [
            "Deals",
            "Explore discounts",
            "Browse sets",
            "Watchlist",
            "Price history",
            "Compare stores",
            "For you",
            "My collection",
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
    # Streamlit otherwise drops filter widgets when their page is no longer rendered.
    for key in list(st.session_state):
        if (
            page != "For you"
            and key.startswith("rec_")
            and not key.startswith(("rec_watch", "rec_detail", "rec_offer", "rec_mark_seen"))
        ):
            st.session_state[key] = st.session_state[key]
        if page != "Deals" and (key.startswith("find_") or key == "finder_photos"):
            st.session_state[key] = st.session_state[key]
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
                if st.button(
                    "Refresh eBay reports",
                    width="stretch",
                    disabled=not cfg.zip_code,
                    help="Check BrickDiscounts for eBay and LEGO prices and recent eBay history. Skips other providers and notifications.",
                ):
                    with st.spinner("Checking BrickDiscounts…"):
                        report = t.refresh_brickdiscounts(db)
                    st.session_state["brickdiscounts_status"] = report
                    st.rerun()
                if report := st.session_state.pop("brickdiscounts_status", None):
                    st.caption(f"BrickDiscounts · {report}")
                if not cfg.zip_code:
                    st.info("Set your delivery ZIP in Settings for live quotes.")
                if not sources.ready("Brick Owl") and (
                    not sources.ready("eBay") or sources.ebay_sandbox()
                ):
                    st.caption("Public deals enabled · direct marketplace search needs live keys.")
                runs = list(
                    db.execute("SELECT * FROM runs WHERE source != 'Desktop' ORDER BY seen DESC")
                )
                if runs:
                    failures = sum(info.startswith("Failed") for _, _, info in runs)
                    st.caption(f"Last check · {t.when(runs[0][1])}")
                    if report := st.session_state.pop("store_retry_result", None):
                        st.caption(report)
                    if (
                        failures
                        and (failed := t.failed_stores(db))
                        and st.button(
                            f"Retry failed store reports ({len(failed)})",
                            width="stretch",
                            disabled=not cfg.zip_code,
                            help="Checks only failed BrickDeals.us stores. No notifications or other marketplace lookups.",
                        )
                    ):
                        with st.spinner("Retrying store reports…"):
                            st.session_state.store_retry_result = t.retry_store_reports(db)
                        st.rerun()
                    with st.expander(
                        f"Source status · {failures} failed" if failures else "Source status"
                    ):
                        for name, stamp, info in runs:
                            st.caption(f"{name} · {t.when(stamp)} · {info}")
                        for stamp, info in db.execute(
                            "SELECT seen, status FROM runs WHERE source='Desktop'"
                        ):
                            st.caption(f"Desktop · {t.when(stamp)} · {info}")
            st.divider()
            st.caption("US prices · shipping included when known · sales tax excluded")
        if demo:
            st.warning(
                "DEMO   /   Fictional listings, sellers and history. Turn off Explore demo to use your own data."
            )
        if saved := st.session_state.pop("bulk_saved", None):
            st.success(
                f"Watching {saved} selected sets. Existing price targets are unchanged."
                if saved != 1
                else "Watching the selected set. Existing price targets are unchanged."
            )
        if message := st.session_state.pop("owl_message", None):
            st.success(message)
        if page != "Deals":
            st.title({"Browse sets": "Set catalog"}.get(page, page))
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
        elif page == "My collection":
            personal.show_collection(db, items)
        elif page == "For you":
            for_you(db, items, cfg, watched)
        elif page == "Alerts":
            alert_controls(db, cfg)
            rows = db.execute("SELECT * FROM notices ORDER BY id DESC LIMIT 100").fetchall()
            if not rows:
                st.info("Your first matching live offer will appear here.")
            for row in rows:
                st.text(t.when(row["seen"]) + " • " + row["summary"])
                if row["url"]:
                    st.link_button("View offer", row["url"], key=str(row["id"]))
        elif page == "Watchlist":
            show_watchlist(db, items, cfg, watched)
        else:
            dashboard(db, items, cfg, t.listings(db, cfg), watched, demo)


main()
