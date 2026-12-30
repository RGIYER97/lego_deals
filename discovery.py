"""US comparison sites and dated community reports. Prices always need checkout review."""

import base64
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import partial
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from deals import EXCLUDE, UNSEALED, D, Offer, clean
from sources import BRICKDEALS_STORES, unpack

SLICKDEALS = "https://slickdeals.net/newsearch.php?q=lego&searcharea=deals&searchin=first&rss=1"
BRICKFACT_STORES = {
    "Walmart": "walmart-com-55",
    "LEGO": "lego-com-43",
    "Best Buy": "bestbuy-com-56",
}
MAX_AGE = 24 * 3600
PRICE = re.compile(r"\$\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?!\d|\.\d)")
SET_NUMBER = re.compile(
    r"(?<![\w$.,])(?:#)?(\d{4,7})(?:-1)?(?!\w|-\d|\s*[- ]?(?:pieces?|pcs?|points)\b)", re.IGNORECASE
)
EXCLUSIONS = re.compile(
    r"\b(?:expired|ymmv|in store only|local only|clearance at my|out of stock|sold out|"
    r"coupon|cashback|gift card|after rebate|with code|membership required|"
    r"canada|cad|australia|aud|uk|eu|mexico|cost per|off orders|light kit|"
    r"buy one|get one|bogo|damaged|open box|auction|polybag only|pre ?order|"
    r"local|after rewards|redeem points)\b"
)
MERCHANTS = {
    "Walmart": r"\bwal[ -]?mart\b",
    "Target": r"\btarget\b",
    "Best Buy": r"\bbest ?buy\b",
    "Amazon": r"\bamazon\b|amzn\.to",
    "eBay": r"\bebay\b",
    "LEGO": r"\blego\.com\b",
    "Mercari": r"\bmercari\b",
}


def quote_for(item, market, price, url, source):
    return Offer(
        id=item.number,
        market=market,
        price=price,
        url=url,
        title=f"LEGO {item.number} {item.name}",
        condition="Unconfirmed new",
        concerns=[f"{source} · verify availability, condition, seller and checkout total"],
    )


def usd(text):
    amounts = PRICE.findall(text)
    if len(amounts) == 1:
        value = D(amounts[0].replace(",", ""))
        if value > 0:
            return value


LEGO_SALE = "https://www.lego.com/en-us/categories/sales-and-deals"


def lego_sale(client, items, stamp):
    response = client.get(LEGO_SALE)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    for script in page.select('script[type="application/ld+json"]'):
        data = json.loads(script.string)
        if (
            not isinstance(data, dict)
            or data.get("@type") != "ItemList"
            or data.get("mainEntityOfPage") != LEGO_SALE
        ):
            continue
        for row in data["itemListElement"]:
            product = row.get("item") or {}
            number = str(product.get("sku"))
            item = items.get(number)
            offer = product.get("offers") or {}
            if not item or not isinstance(offer, dict):
                continue
            url = product.get("url", "")
            price = str(offer.get("price"))
            if (
                product.get("@type") == "Product"
                and offer.get("availability") == "https://schema.org/InStock"
                and offer.get("priceCurrency") == "USD"
                and offer.get("url", url) == url
                and re.fullmatch(r"https://www\.lego\.com/en-us/product/[a-z0-9-]+-" + number, url)
                and re.fullmatch(r"\d+(?:\.\d{1,2})?", price)
                and 0 < D(price) < item.msrp
            ):
                yield stamp, quote_for(item, "LEGO", D(price), url, "LEGO US Sale")
        return
    raise ValueError("Missing LEGO US sale list")


class StoreFeedError(ValueError):
    """Safe, fixed messages for the dashboard when a store feed cannot be read."""


def brickdeals_link(link, slug, number):
    href = link.get("href", "")
    product = link.get("data-id", "")
    # Some stores now publish a local card URL and a separate encoded referral.
    if slug in {"target", "walmart", "macys", "scheels"} and href.startswith("?"):
        if href != f"?marketplace={slug}&itemId={product}":
            return
        encoded = link.get("data-u", "")
        if not encoded or len(encoded) > 512:
            return
        try:
            href = base64.b64decode(encoded, validate=True).decode("ascii")
        except ValueError:
            return
        # Fall through to the same strict store, product and host checks as plain links.
    if slug == "amazon":
        match = re.fullmatch(r"https://www\.amazon\.com/dp/([A-Z0-9]{10})(?:\?.*)?", href)
        if match and match[1] == product:
            return href.split("?")[0]
    elif slug == "walmart":
        if re.fullmatch(r"\d{5,15}", product) and re.fullmatch(
            r"https://mavely\.app\.link/[a-zA-Z0-9]+", href
        ):
            return "https://www.walmart.com/ip/" + product
    elif product == number:
        if slug == "fleetfarm":
            pattern = r"https://www\.fleetfarm\.com/detail/lego/\d+"
        elif slug == "hobbytown":
            pattern = rf"https://www\.hobbytown\.com/[a-z0-9-]+-leg{number}/p\d+"
        else:
            pattern = r"https://mavely\.app\.link/[a-zA-Z0-9]+"
        if re.fullmatch(pattern, href):
            return href


def brickdeals(client, items, stamp, *, slug):
    market = BRICKDEALS_STORES[slug]
    response = client.get("https://www.brickdeals.us/?marketplace=" + slug)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    updated = page.select_one(".last-updated-time")
    if not updated:
        raise StoreFeedError("Store page has no update time")
    local = datetime.strptime(updated.get_text(strip=True), "Last updated on %m/%d/%Y %I:%M %p PT")
    seen = int(local.replace(tzinfo=ZoneInfo("America/Los_Angeles")).timestamp())
    if not stamp - MAX_AGE < seen <= stamp:
        raise StoreFeedError("Store timestamp is in the future or at least 24 hours old")
    # Secondary links in the same card can belong to a different store.
    cards = page.select("div.description > a.productLink")
    parsed = False
    for link in cards:
        if link.get("data-marketplace", "").lower() != slug:
            continue
        label = link.parent.find("span", class_="legoSetNumber", recursive=False)
        title = link.select_one(".titleBar .title")
        amount = link.select_one(".titleBar .price")
        if not (label and title and amount):
            continue
        number = label.get_text(strip=True)
        name = title.get_text(" ", strip=True)
        if not re.fullmatch(r"\d{3,7}", number) or not name.endswith(" " + number):
            continue
        text = amount.get_text(strip=True)
        if not PRICE.fullmatch(text):
            continue
        url = brickdeals_link(link, slug, number)
        if not url:
            continue
        parsed = True
        item = items.get(number)
        price = usd(text)
        if (
            not item
            or not price
            or price >= item.msrp
            or EXCLUSIONS.search(clean(link.get_text(" ", strip=True)))
        ):
            continue
        source = "BrickDeals.us"
        if url.startswith("https://mavely.app.link/"):
            source += " referral link"
        quote = quote_for(item, market, price, url, source)
        if slug == "walmart" and any(
            field.get_text(strip=True) == "Walmart.com"
            and str(field.previous_sibling).strip() == "Sold by:"
            for field in link.parent.select("span.value")
        ):
            quote.seller = "Walmart.com"
        yield seen, quote
    if not parsed:
        raise StoreFeedError("No valid store cards found · check links and page format")


def brickfact(client, items, stamp, *, stores=BRICKFACT_STORES):
    for market, slug in stores.items():
        response = client.get("https://brickfact.com/retailer/" + slug)
        response.raise_for_status()
        page = BeautifulSoup(response.text, "html.parser")
        script = page.select_one("script#brickfact-public-data")
        if not script or not script.string:
            raise ValueError("Missing BrickFact data")
        data = json.loads(script.string)
        if data["route"]["locale"] != "en-us" or data["route"]["path"] != "/retailer/" + slug:
            raise ValueError("Unexpected storefront")
        links = {}
        for link in page.select('a[href^="/sets/"]'):
            match = re.fullmatch(r"/sets/[a-z0-9-]+-(\d{3,7})", link["href"])
            if match:
                links[match[1]] = "https://brickfact.com" + link["href"]
        for row in data["state"]["sets"]["list"]:
            number = str(row["id"])
            deal = row.get("bestDeal") or {}
            if number not in items or number not in links or deal.get("currency") != "usd":
                continue
            price = D(str(deal.get("retailerPrice") or 0))
            if price > 0:
                yield (
                    stamp,
                    quote_for(
                        items[number],
                        market,
                        price,
                        links[number],
                        "BrickFact US · shipping may be included",
                    ),
                )


BRICKDISCOUNTS = "https://brickdiscounts.com/"
EBAY_MAX_AGE = 6 * 3600
EBAY_DEALS = BRICKDISCOUNTS + "lego-deals-on-ebay/"


def ebay_listing(card):
    """Strip referral parameters. Reject conflicting or off-site listing links."""
    links = card.select(".deal-cta[href], .deal-title a[href], .deal-media a[href]")
    urls = {a["href"].split("?")[0] for a in links}
    if len(urls) == 1:
        url = urls.pop()
        if re.fullmatch(r"https://www\.ebay\.com/itm/[0-9]{9,15}", url):
            return url


def screened_listings(client):
    """Only attribute the published feedback floor to listings on the screened page."""
    response = client.get(EBAY_DEALS)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    intro = page.select_one(".ebay-deals__intro")
    if not intro or "from sellers with 98%+ positive feedback" not in intro.get_text(
        " ", strip=True
    ):
        return set()
    return {
        (number.get_text(strip=True), url)
        for card in page.select("article.deal-card")
        if (number := card.select_one(".deal-setnum")) and (url := ebay_listing(card))
    }


def deal_card(card, items, stamp):
    fields = [
        card.select_one(sel) for sel in (".deal-setnum", ".retailer", ".deal-price", ".deal-asof")
    ]
    if not all(fields):
        return
    number, market, amount, checked = [field.get_text(strip=True) for field in fields]
    age = re.fullmatch(r"Checked (\d+) (second|minute|hour)s? ago", checked, re.IGNORECASE)
    if (
        number not in items
        or market not in ("LEGO", "eBay")
        or not age
        or not PRICE.fullmatch(amount)
    ):
        return
    price = usd(amount)
    seen = stamp - int(age[1]) * {"second": 1, "minute": 60, "hour": 3600}[age[2].lower()]
    if not price or seen <= stamp - MAX_AGE:
        return
    link = f"{BRICKDISCOUNTS}sets/{number}/"
    if fields[0].get("href", link) != link:
        return
    item = items[number]
    offer = quote_for(item, market, price, link, "BrickDiscounts · shipping may be included")
    if market == "eBay" and card.select_one(".deal-cta[href]") and not ebay_listing(card):
        return
    if market == "eBay" and (url := ebay_listing(card)):
        if seen <= stamp - EBAY_MAX_AGE:
            return
        image = card.select_one(".deal-media img[alt]")
        if image and not image["alt"].strip().endswith(" " + number):
            return
        offer.url = url
        if ship := card.select_one(".deal-ship"):
            label = ship.get_text(" ", strip=True)
            if label.casefold() == "free shipping":
                shipping = D(0)
            elif re.fullmatch(r"incl\. \$[0-9]+(?:\.[0-9]{1,2})? shipping", label, re.IGNORECASE):
                shipping = usd(label)
            else:
                return
            if shipping is None or shipping >= price:
                return
            # The headline already includes shipping. Preserve its total exactly.
            offer.price = price - shipping
            offer.us_shipping = shipping
            offer.concerns = [
                "BrickDiscounts · US shipping estimate included. Verify listing, seller and checkout price."
            ]
    return seen, offer


def brickdiscounts(client, items, stamp):
    quotes = []
    for page_no in range(1, 21):
        url = BRICKDISCOUNTS + (f"?bd_page={page_no}" if page_no > 1 else "")
        response = client.get(url)
        response.raise_for_status()
        page = BeautifulSoup(response.text, "html.parser")
        cards = page.select("article.deal-card")
        if not cards:
            raise ValueError("Missing BrickDiscounts listings")
        for card in cards:
            if entry := deal_card(card, items, stamp):
                quotes.append(entry)
        more = page.select_one('a[rel~="next"]')
        # Keep the existing two-page fallback for cards without listing buttons.
        if not more and (page_no > 1 or page.select_one(".deal-cta")):
            break
        if more and more.get("href") != f"{BRICKDISCOUNTS}?bd_page={page_no + 1}":
            raise ValueError("Unexpected BrickDiscounts pagination")
    else:
        raise ValueError("Incomplete BrickDiscounts page range")

    screened = set()
    if any(o.us_shipping is not None for _, o in quotes):
        try:
            screened = screened_listings(client)
        except httpx.HTTPError:
            pass  # Keep prices, with no seller claims, if the screening page is unavailable.
    for seen, offer in quotes:
        if (offer.id, offer.url) in screened:
            offer.reported_positive_floor = D(98)
        yield seen, offer


def community_offer(source, items, title, url, detail=""):
    title = html.unescape(title)
    words = clean(title)
    if EXCLUSIONS.search(words) or EXCLUSIONS.search(clean(detail)) or UNSEALED.search(words):
        return
    if re.search(r"\$[\d.,]+\s*(?:off|credit|back)\b|[£€]|\b(?:CA|AU|NZ)\$", title, re.IGNORECASE):
        return
    price = usd(title)
    numbers = set(SET_NUMBER.findall(title))
    if not price or len(numbers) != 1:
        return
    item = items.get(numbers.pop())
    if not item or price >= item.msrp or price < item.msrp * D(".10"):
        return
    if EXCLUDE.search(words.replace(clean(item.name), "set name", 1)):
        return
    try:
        link = urlsplit(url)
    except ValueError:
        return
    if link.scheme != "https" or link.netloc != link.hostname or re.search(r"\s", url):
        return
    if source == "Slickdeals":
        if link.hostname not in (
            "slickdeals.net",
            "www.slickdeals.net",
        ) or not link.path.startswith("/f/"):
            return
        if "lego" not in words.split():
            return
    elif link.hostname not in ("www.reddit.com", "reddit.com") or not re.fullmatch(
        r"/r/legodeal/comments/[a-z0-9]+(?:/[\w-]*)?/?", link.path, re.IGNORECASE
    ):
        return
    merchants = [
        name
        for name, pattern in MERCHANTS.items()
        if re.search(pattern, title + " " + detail, re.IGNORECASE)
    ]
    market = merchants[0] if len(merchants) == 1 else "Other"
    return quote_for(
        item,
        market,
        price,
        link._replace(query="", fragment="").geturl(),
        source + " community report",
    )


def slickdeals(client, items, stamp):
    response = client.get(SLICKDEALS)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    if root.find("channel") is None:
        raise ValueError("Unexpected RSS feed")
    for post in root.findall("./channel/item"):
        try:
            published = parsedate_to_datetime(post.findtext("pubDate") or "")
            # RSS dates with the -0000 offset represent UTC but parse as naive.
            if published.tzinfo is None:
                published = published.replace(tzinfo=UTC)
            seen = int(published.timestamp())
        except (TypeError, ValueError, OverflowError):
            continue
        if not stamp - MAX_AGE < seen <= stamp:
            continue
        offer = community_offer(
            "Slickdeals",
            items,
            post.findtext("title") or "",
            post.findtext("link") or "",
            post.findtext("description") or "",
        )
        if offer:
            yield seen, offer


def reddit(client, items, stamp):
    headers = {
        "User-Agent": "macos:personal.lego.deal.finder:v1.0 (by /u/"
        + os.environ["REDDIT_USERNAME"]
        + ")"
    }
    token = unpack(
        client.post(
            "https://www.reddit.com/api/v1/access_token",
            headers=headers,
            auth=(os.environ["REDDIT_CLIENT_ID"], os.environ["REDDIT_CLIENT_SECRET"]),
            data={"grant_type": "client_credentials", "scope": "read"},
        )
    )
    headers["Authorization"] = "Bearer " + token["access_token"]
    posts = unpack(
        client.get(
            "https://oauth.reddit.com/r/legodeal/new",
            params={"limit": 100, "raw_json": 1},
            headers=headers,
        )
    )
    for entry in posts["data"]["children"]:
        post = entry["data"]
        seen = int(post["created_utc"])
        if (
            not stamp - MAX_AGE < seen <= stamp
            or post.get("removed_by_category")
            or post.get("stickied")
        ):
            continue
        if re.search(r"expired|local|ymmv|dead", post.get("link_flair_text") or "", re.IGNORECASE):
            continue
        offer = community_offer(
            "r/legodeal",
            items,
            post["title"],
            "https://www.reddit.com" + post["permalink"],
            post.get("domain") or "",
        )
        if offer:
            yield seen, offer


def brickpicker(client, items, stamp):
    for number, item in items.items():
        if not number.isdecimal():
            continue
        response = client.get(
            f"https://api.brickpicker.com/api/v1/set/{number}/retail-prices",
            headers={"Authorization": "Bearer " + os.environ["BRICKPICKER_KEY"]},
        )
        if response.status_code == 404:
            continue
        body = unpack(response)
        data = body["data"]
        if str(data["setNumber"]) != number:
            raise ValueError("Mismatched BrickPicker set")
        store = data.get("walmart") or {}
        if store.get("inStock") is True and store.get("price"):
            price = D(str(store["price"]))
            if price > 0:
                link = "https://www.walmart.com/search?q=lego+" + number
                yield stamp, quote_for(item, "Walmart", price, link, "BrickPicker · Walmart search")
        if body.get("meta", {}).get("rate_limit", {}).get("remaining") == 0:
            break


PROVIDERS = {
    "LEGO US Sale": lego_sale,
    "BrickFact eBay": partial(brickfact, stores={"eBay": "ebay-93"}),
    **{
        f"BrickDeals.us · {market}": partial(brickdeals, slug=slug)
        for slug, market in BRICKDEALS_STORES.items()
    },
    "BrickFact": brickfact,
    "BrickDiscounts": brickdiscounts,
    "Slickdeals": slickdeals,
    "r/legodeal": reddit,
    "BrickPicker": brickpicker,
}
