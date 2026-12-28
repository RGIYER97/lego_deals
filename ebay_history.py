"""Shipping-inclusive daily US asking prices from BrickDiscounts, separate from sold data."""

import json
import re
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from deals import D

DAY = 86400
MIN_DAYS = 14
MAX_AGE = 7 * DAY


def set_url(number):
    if not re.fullmatch(r"[0-9]{3,7}", number):
        raise ValueError("Unsupported set number")
    return f"https://brickdiscounts.com/sets/{number}/"


def day_number(stamp):
    return (
        datetime.fromtimestamp(stamp, ZoneInfo("America/New_York")).date().toordinal()
        - datetime(1970, 1, 1).toordinal()
    )


def fetch(client, number):
    response = client.get(set_url(number), timeout=8)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    label = page.select_one("h1 .setpage__num")
    if not label or label.get_text(strip=True) != number:
        raise ValueError("Wrong set")
    script = page.select_one('script.pchart-data[type="application/json"]')
    if not script:
        return {}
    for chart in json.loads(script.string)["charts"]:
        if chart.get("key") != "ebay" or chart.get("ebay") is not True:
            continue
        if not any(
            "Lowest new, buy-it-now eBay listing each day, shipping included"
            in p.get_text(" ", strip=True)
            for p in page.select(".pchart__note")
        ):
            raise ValueError("Unknown eBay price basis")
        points = {}
        for day, price in chart["p"]:
            if type(day) is not int or type(price) is not int or price <= 0 or day in points:
                raise ValueError("Invalid daily price")
            points[day] = price
        return points
    return {}


def refresh(db, client, numbers, stamp, *, limit=8):
    """Refresh a bounded set of public histories, keeping the last good copy on failure."""
    prior = {n: checked for n, checked in db.execute("SELECT number,checked FROM ebay_history")}
    pending = [n for n in dict.fromkeys(numbers) if stamp - prior.get(n, -DAY) >= DAY]
    pending.sort(key=lambda n: prior.get(n, 0))
    done = failed = 0
    for number in pending[:limit]:
        try:
            points = fetch(client, number)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                points = {}
            else:
                return f"Failed after {done} checks · previous history retained"
        except httpx.HTTPError:
            return f"Failed after {done} checks · previous history retained"
        except (ValueError, TypeError, AttributeError, KeyError):
            failed += 1
            continue
        with db:
            if points or number not in prior:
                db.execute(
                    "INSERT OR REPLACE INTO ebay_history VALUES (?,?,?)",
                    (number, stamp, json.dumps(points)),
                )
        done += 1
    return f"{done} checked · {failed} failed · {len(pending) - done - failed} pending"


def windows(db, stamp):
    """Require two weeks of observations in the prior 90 days. Exclude today's quote."""
    today = day_number(stamp)
    result = {}
    for n, doc in db.execute(
        "SELECT number,points FROM ebay_history WHERE checked BETWEEN ? AND ?",
        (stamp - MAX_AGE, stamp),
    ):
        points = {
            int(day): D(price) / 100
            for day, price in json.loads(doc).items()
            if today - 90 <= int(day) < today
        }
        if len(points) >= MIN_DAYS and max(points) >= today - 7:
            result[n] = points
    return result


def compare(result, offer, points):
    """Apply a conservative asking-price fallback only when comparable sold data is missing."""
    prices = list(points.values())
    result.ebay_days = len(prices)
    result.ebay_low = min(prices)
    result.ebay_typical = median(prices)
    result.ebay_discount = 100 * (1 - offer.known_cost / result.ebay_typical)
    result.at_ebay_low = offer.known_cost <= result.ebay_low
    if result.points["Market comparison"] is None:
        result.points["Market comparison"] = round(
            10 * max(D(0), min(D(1), result.ebay_discount / 20))
        )
        result.comparison_store = "eBay history"
