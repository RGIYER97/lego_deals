"""Read-only marketplace and catalog adapters. Never log request URLs or response bodies."""

import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median
from urllib.parse import quote

import httpx

from deals import Benchmark, D, Offer, Set, cents, complaints, issues

BRICKDEALS_STORES = {
    "amazon": "Amazon",
    "target": "Target",
    "walmart": "Walmart",
    "macys": "Macy's",
    "scheels": "Scheels",
    "fleetfarm": "Fleet Farm",
    "hobbytown": "HobbyTown",
}

KEYS = {
    "LEGO US Sale": [],
    "BrickFact eBay": [],
    **{f"BrickDeals.us · {market}": [] for market in BRICKDEALS_STORES.values()},
    "eBay": ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"],
    "Brick Owl": ["BRICKOWL_KEY"],
    "Brickset": ["BRICKSET_KEY"],
    "BrickPicker": ["BRICKPICKER_KEY"],
    "r/legodeal": ["REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USERNAME"],
    "BrickFact": [],
    "Brick Insights": [],
    "BrickDiscounts": [],
    "Slickdeals": [],
    "BrickEconomy": ["BRICKECONOMY_KEY"],
    "BrickLink": [
        "BRICKLINK_CONSUMER_KEY",
        "BRICKLINK_CONSUMER_SECRET",
        "BRICKLINK_TOKEN",
        "BRICKLINK_TOKEN_SECRET",
    ],
}


def ready(source):
    return all(os.getenv(k) for k in KEYS[source])


def ebay_sandbox():
    return "-SBX-" in os.getenv("EBAY_CLIENT_ID", "").upper()


def sold_url(item, condition="Unknown"):
    terms = f"LEGO {item.code} -instructions -boxonly -lights -case -parts"
    if condition == "Sealed":
        terms += " sealed"
    elif condition == "Complete used":
        terms += " complete used"
    return f"https://www.ebay.com/sch/i.html?_nkw={quote(terms)}&LH_Sold=1&LH_Complete=1&_sop=13"


def amazon_discounts(client, items, stamp):
    """Latest advertised price per set in Brickset's US Bargain Watch RSS feed."""
    response = client.get("https://brickset.com/feed/amazon/us")
    response.raise_for_status()
    try:
        posts = ET.fromstring(response.content).findall("./channel/item")
    except ET.ParseError as exc:
        raise ValueError("Invalid discount feed") from exc
    discounts = {}
    for post in posts:
        published = int(parsedate_to_datetime(post.findtext("pubDate")).timestamp())
        if not stamp - 86400 <= published <= stamp:
            continue
        for row in (post.findtext("description") or "").split("</tr>"):
            product = re.search(r"amazon\.com/dp/([A-Z0-9]{10})[^>]*>\s*(\d{3,7})\s*</a>", row)
            amount = re.search(r"<td>\s*\$([\d,]+\.\d{2})\b", row)
            if not product or not amount:
                continue
            asin, number = product.groups()
            if number not in items or (number in discounts and discounts[number][0] >= published):
                continue
            item = items[number]
            offer = Offer(
                id=asin,
                market="Amazon",
                title=f"LEGO {number} {item.name} sealed",
                price=cents(amount[1].replace(",", "")),
                condition="Sealed",
                url=f"https://www.amazon.com/dp/{asin}",
                concerns=[
                    "Brickset Bargain Watch · confirm condition, availability, seller and delivery"
                ],
            )
            discounts[number] = published, offer
    return discounts


def unpack(response):
    response.raise_for_status()
    return response.json()


def message(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} • check credentials, permissions or quota"
    if isinstance(exc, httpx.RequestError):
        return "Network unavailable or timeout"
    return "Unexpected or incomplete provider response"


def brickset_rows(client, year, theme="", *, extended=True):
    page_size = 500
    page = 1
    while True:
        params = {
            "year": str(year),
            "pageNumber": page,
            "pageSize": page_size,
            "extendedData": int(extended),
        }
        if theme:
            params["theme"] = theme
        body = unpack(
            client.post(
                "https://brickset.com/api/v3.asmx/getSets",
                timeout=45,
                data={
                    "apiKey": os.environ["BRICKSET_KEY"],
                    "userHash": "",
                    "params": json.dumps(params),
                },
            )
        )
        if body.get("status") != "success":
            raise ValueError()
        expected = min(page_size, body["matches"] - (page - 1) * page_size)
        if len(body["sets"]) != expected:
            raise ValueError("Incomplete Brickset page")
        yield from body["sets"]
        if page * page_size >= body["matches"]:
            break
        page += 1
        if page > 50:
            raise ValueError()


def brickset(client, year, theme=""):
    for raw in brickset_rows(client, year, theme):
        r = {k.lower(): v for k, v in raw.items()}
        price = ((r.get("legocom") or {}).get("US") or {}).get("retailPrice")
        if (
            not price
            or D(str(price)) <= 0
            or int(r.get("pieces") or 0) < 1
            or not re.fullmatch(r"\d{3,7}", r.get("number") or "")
            or r.get("released") is False
            or not r.get("name")
        ):
            continue
        variant = int(r.get("numbervariant", 1))
        if not 1 <= variant <= 99:
            continue
        yield Set(
            number=r["number"] + (f"-{variant}" if variant != 1 else ""),
            name=r["name"],
            theme=r["theme"],
            year=r["year"],
            pieces=r["pieces"],
            min_age=(r.get("agerange") or {}).get("min") or None,
            msrp=price,
            verified=False,
            source=f"https://brickset.com/sets/{r['number']}-{variant}",
        )


def economy(client, item):
    data = unpack(
        client.get(
            "https://www.brickeconomy.com/api/v1/set/" + item.variant,
            params={"currency": "USD"},
            headers={"x-apikey": os.environ["BRICKECONOMY_KEY"]},
        )
    )["data"]
    if data["set_number"] != item.variant:
        raise ValueError()
    update = {"retired": data["retired"], "estimate": data.get("current_value_new")}
    if not item.verified and data.get("retail_price_us"):
        update.update(
            msrp=data["retail_price_us"],
            verified=True,
            source="https://www.brickeconomy.com/set/" + item.variant,
        )
    return Set.model_validate(item.model_dump() | update)


def sold(client, item, condition):
    body = unpack(
        client.get(
            "https://api.bricklink.com/api/store/v1/items/SET/" + item.variant + "/price",
            params={
                "guide_type": "sold",
                "country_code": "US",
                "currency_code": "USD",
                "new_or_used": "N" if condition == "Sealed" else "U",
            },
        )
    )
    data = body["data"]
    if data["currency_code"] != "USD" or data["new_or_used"] != (
        "N" if condition == "Sealed" else "U"
    ):
        raise ValueError()
    prices = [
        D(str(r["unit_price"]))
        for r in data.get("price_detail", [])
        if int(r.get("quantity", 1)) == 1 and D(str(r["unit_price"])) > 0
    ]
    return Benchmark(median=median(prices), count=len(prices)) if prices else None


def bricklink_client():
    from authlib.integrations.httpx_client import OAuth1Client

    return OAuth1Client(*(os.environ[k] for k in KEYS["BrickLink"]), timeout=15)


def owl(client, item):
    def get(path, **params):
        result = unpack(
            client.get(
                "https://api.brickowl.com/v1/catalog/" + path,
                headers={
                    "Authorization": "Bearer " + os.environ["BRICKOWL_KEY"],
                    "User-Agent": "PersonalLEGODealFinder/1.0",
                },
                params=params,
            )
        )
        if isinstance(result, dict):
            if path == "id_lookup":
                result = result["boids"]
            elif all(key.isdecimal() for key in result):
                result = list(result.values())
        if not isinstance(result, list):
            raise TypeError()
        return result

    ids = get("id_lookup", id=item.variant, id_type="bl_item_no", type="Set")
    if not ids:
        return []
    if len(ids) != 1:
        return []
    code = str(ids[0]["boid"] if isinstance(ids[0], dict) else ids[0])
    if not re.fullmatch(r"[0-9-]+", code):
        raise ValueError()
    rows = get(
        "availability",
        boid=code,
        country="US",
        store_country="US",
        condition="news",
        quantity=1,
        limit=20,
    )
    result = []
    for row in rows:
        if (
            row.get("lot_condition", "news") != "news"
            or row.get("country", "US") != "US"
            or row.get("set_number", item.variant) != item.variant
            or not row.get("open", True)
            or int(row.get("bulk_qty", 1)) > 1
        ):
            continue
        value = row.get("price_usd")
        currency = row.get("currency") or row.get("currency_code") or row.get("base_currency")
        if value is None and currency == "USD":
            value = row.get("price")
        lot = row.get("lot_id", row.get("inventory_id"))
        if not value or not lot:
            continue
        url = row.get("url") or ""
        if not re.fullmatch(r"https://[a-zA-Z0-9-]+\.brickowl\.com/\S+", url):
            url = "https://www.brickowl.com/boid/" + code
        # One set must meet both the checkout minimum and the average lot minimum.
        minima = [D(str(row.get(field) or 0)) for field in ("minimum_order", "minimum_lot_average")]
        if int(row.get("qty", 1)) < 1 or (currency == "USD" and max(minima) > D(str(value))):
            continue
        count = str(row.get("feedback_count", ""))
        # Feedback volume cannot establish a positive rating or a delivery quote.
        result.append(
            Offer(
                id=str(lot),
                market="Brick Owl",
                title=f"LEGO {item.code} {item.name} sealed",
                price=cents(value),
                condition="Sealed",
                seller=str(row.get("store_name") or row.get("store_id") or ""),
                url=url,
                feedback_count=int(count) if count.isdecimal() else None,
                concerns=["Confirm lot, seller and checkout quote on Brick Owl"],
            )
        )
    return result


def usd(money):
    if not money or money.get("currency") != "USD" or money.get("value") is None:
        return None
    return D(str(money["value"]))


def ebay_offer(raw, now):
    price = usd(raw.get("price"))
    if not price or "FIXED_PRICE" not in raw.get("buyingOptions", []):
        return None
    if raw.get("itemEndDate") and datetime.fromisoformat(raw["itemEndDate"]) <= now:
        return None
    available = raw.get("estimatedAvailabilities") or []
    if available and not any(
        x.get("estimatedAvailabilityStatus") in {"IN_STOCK", "LIMITED_STOCK"} for x in available
    ):
        return None
    costs = [
        usd(x.get("shippingCost"))
        for x in raw.get("shippingOptions", [])
        if "PICKUP" not in x.get("type", "").upper()
        and "pickup" not in x.get("shippingServiceCode", "").lower()
    ]
    shipping = min((x for x in costs if x is not None), default=None)
    seller = raw.get("seller") or {}
    condition = {"1000": "Sealed", "3000": "Complete used"}.get(
        str(raw.get("conditionId")), "Unknown"
    )
    reasons = []
    if raw.get("itemGroupHref") or raw.get("primaryItemGroup"):
        reasons.append("Check listing variation")
    if raw.get("lotSize", 1) not in (1, "1"):
        reasons.append("Multiple items")
    if not seller.get("username"):
        reasons.append("No seller identity")
    if not raw.get("itemWebUrl"):
        reasons.append("Missing listing link")
    fees = D(0)
    for fee in raw.get("additionalFees", []) or []:
        amount = usd(fee.get("amount") or fee)
        if amount is None:
            fees = None
            break
        fees += amount
    return Offer(
        id=raw["itemId"],
        market="eBay",
        url=raw.get("itemWebUrl", ""),
        image=(raw.get("image") or {}).get("imageUrl", ""),
        title=raw["title"],
        price=price,
        shipping=shipping,
        fees=fees,
        condition=condition,
        positive=seller.get("feedbackPercentage"),
        feedback=seller.get("feedbackScore"),
        seller=seller.get("username", ""),
        domestic=raw.get("itemLocation", {}).get("country") == "US",
        protected=raw.get("buyerProtectionEligible"),
        concerns=reasons,
    )


class Ebay:
    def __init__(self, client, zipcode):
        if ebay_sandbox():
            raise ValueError("Sandbox credentials cannot retrieve live listings")
        self.client = client
        token = unpack(
            client.post(
                "https://api.ebay.com/identity/v1/oauth2/token",
                auth=tuple(os.environ[k] for k in KEYS["eBay"]),
                data={
                    "grant_type": "client_credentials",
                    "scope": "https://api.ebay.com/oauth/api_scope",
                },
            )
        )
        self.headers = {
            "Authorization": "Bearer " + token["access_token"],
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
            "X-EBAY-C-ENDUSERCTX": "contextualLocation=country%3DUS%2Czip%3D" + zipcode,
        }
        self.zip = zipcode
        self.reviews = {}
        self.review_error = None

    def get(self, path, **params):
        data = unpack(
            self.client.get("https://api.ebay.com/" + path, params=params, headers=self.headers)
        )
        if data.get("warnings") or data.get("errors"):
            raise ValueError()
        return data

    def check_reviews(self, offer, public_id=None):
        if not offer.seller:
            return
        lookup = public_id or offer.seller
        if lookup not in self.reviews:
            try:
                data = self.get(
                    "commerce/feedback/v1/feedback",
                    user_id=lookup,
                    filter="role:BUYER,period:180",
                    sort="TIME",
                    limit=50,
                )
                entries = data["feedbackEntries"]
                human = [e for e in entries if not e.get("automatedFeedback")]
                self.reviews[lookup] = (
                    len(human),
                    complaints(human) if human else ["No recent buyer reviews"],
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                self.review_error = message(exc)
                self.reviews[lookup] = (None, ["Seller comments unavailable"])
        offer.comments_checked, flags = self.reviews[lookup]
        offer.concerns.extend(flags)

    def search(self, items, settings, query, sort, targets=None):
        now = datetime.now(UTC)
        data = self.get(
            "buy/browse/v1/item_summary/search",
            q=query,
            sort=sort,
            limit=100,
            filter=f"buyingOptions:{{FIXED_PRICE}},itemLocationCountry:US,deliveryCountry:US,deliveryPostalCode:{self.zip}",
        )
        results = []
        verified = 0
        for raw in data.get("itemSummaries", []):
            numbers = set(re.findall(r"\b\d{3,7}\b", raw["title"]))
            matches = [item for item in items if item.code in numbers]
            if len(matches) != 1:
                continue
            item = matches[0]
            o = ebay_offer(raw, now)
            if not o:
                continue
            if o.condition == "Complete used" and not settings.used:
                continue
            if o.price > max(settings.ceiling(item.msrp), (targets or {}).get(item.number, 0)):
                continue
            if issues(item, o.title, o.condition):
                results.append((item.number, o))
                continue
            if verified >= 10:
                o.concerns.append("Detail check deferred")
            else:
                verified += 1
                try:
                    detail = self.get("buy/browse/v1/item/" + quote(o.id, safe=""))
                    if detail.get("itemId") != o.id:
                        raise ValueError()
                    o = ebay_offer(detail, now)
                    if not o:
                        continue
                    if not detail.get("estimatedAvailabilities"):
                        o.concerns.append("Stock unconfirmed")
                    summary = (
                        (detail.get("shortDescription") or "")
                        + " "
                        + (detail.get("conditionDescription") or "")
                    )
                    if issues(item, o.title + " " + summary, o.condition):
                        o.concerns.append("Check description")
                    if (
                        o.feedback
                        and o.feedback >= settings.feedback
                        and o.positive
                        and o.positive >= settings.positive
                    ):
                        self.check_reviews(o, detail.get("seller", {}).get("userId"))
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 404:
                        continue
                    raise
            results.append((item.number, o))
        return results
