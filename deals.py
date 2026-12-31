"""Pure matching and price rules. All monetary inputs are USD, before tax."""

import re
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

Money = Annotated[Decimal, Field(ge=0, max_digits=11, decimal_places=2)]
Number = Annotated[str, Field(pattern=r"^\d{3,7}(-[1-9]\d?)?$")]
Market = Literal[
    "eBay",
    "Brick Owl",
    "BrickLink",
    "Amazon",
    "Target",
    "Walmart",
    "LEGO",
    "Best Buy",
    "Macy's",
    "Scheels",
    "Fleet Farm",
    "HobbyTown",
    "Mercari",
    "Other",
]
Condition = Literal["Sealed", "Unconfirmed new", "Complete used", "Unknown"]
D = Decimal
CENT = D(".01")


class Model(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True, extra="forbid", allow_inf_nan=False, validate_default=True
    )


class FanRating(Model):
    site: str
    stars: D = Field(gt=0, le=5)
    votes: int | None = Field(default=None, gt=0)
    url: str
    checked: int


class Set(Model):
    ratings: list[FanRating] = Field(default_factory=list, exclude=True)

    @property
    def stars(self):
        if self.ratings:
            return (sum(r.stars for r in self.ratings) / len(self.ratings)).quantize(
                D(".1"), rounding=ROUND_HALF_UP
            )

    number: Number
    name: str = Field(min_length=1)
    theme: str = Field(min_length=1)
    year: int = Field(ge=1949, le=2100)
    pieces: int = Field(gt=0)
    min_age: float | None = Field(default=None, gt=0, le=99)
    msrp: Money = Field(gt=0)
    source: str = "Manual"
    retired: bool | None = None
    estimate: Money | None = None
    verified: bool = True

    @field_validator("min_age", mode="before")
    @classmethod
    def optional_age(cls, value):
        return None if value == "" else value

    @property
    def code(self):
        return self.number.split("-")[0]

    @property
    def variant(self):
        return self.number if "-" in self.number else self.number + "-1"


class Tier(Model):
    percent: D = Field(ge=0, le=100)
    savings: Money


BANDS = [(400, 20, 100), (200, 25, 50), (100, 25, 25), (50, 30, 15), (0, 35, 10)]


class AlertRules(Model):
    allowance: Money = D(0)
    min_pieces: int = Field(default=201, ge=1)
    min_off: D = Field(default=30, ge=0, le=100)
    savings: Money = D(0)
    min_score: int = Field(default=0, ge=0, le=100)
    min_confidence: int = Field(default=0, ge=0, le=100)
    group_id: int | None = Field(default=None, ge=1)
    skip_owned: bool = True
    recommended_only: bool = False
    min_stars: D = Field(default=0, ge=0, le=5)
    repeat_drop: D = Field(default=5, gt=0, le=100)
    watched_only: bool = False
    delivered_only: bool = False
    reliable_only: bool = False
    qualified_only: bool = False
    seller_changes: bool = True
    ebay_low_only: bool = False


class StorePreferences(Model):
    excluded: list[Market] = Field(default_factory=list)
    allowances: dict[Market, Money] = Field(default_factory=dict)

    owl_shipping_percent: int = Field(default=0, ge=0, le=200)

    def owl_rate(self, offer):
        if offer.market == "Brick Owl" and offer.shipping is None and offer.us_shipping is None:
            return D(self.owl_shipping_percent) / 100
        return D(0)

    def allowance_for(self, offer, default):
        # An explicit zero is intentional, even with a nonzero default.
        fixed = self.allowances.get(offer.market, default)
        rate = self.owl_rate(offer)
        return max(fixed, cents(offer.price * rate)) if rate else fixed

    def extra(self, offer, default):
        return offer.extra_cost(self.allowance_for(offer, default))

    def required_drop(self, offer, default, ceiling):
        """Recalculate percentage shipping at the target price, rounded to cents."""
        gap = offer.known_cost + self.extra(offer, default) - ceiling
        rate = self.owl_rate(offer)
        if gap <= 0 or not rate:
            return max(D(0), gap)
        available = ceiling - (offer.fees or 0)
        target = cents(available / (1 + rate))
        if target + cents(target * rate) > available:
            target -= CENT
        fixed = self.allowances.get(offer.market, default)
        return offer.price - min(target, available - fixed)


class Settings(Model):
    stores: StorePreferences = Field(default_factory=StorePreferences)
    alerts: AlertRules = Field(default_factory=AlertRules)
    zip_code: str = Field(default="", pattern=r"^(\d{5})?$")
    positive: D = Field(default=99, ge=0, le=100)
    feedback: int = Field(default=100, ge=1)
    tiers: list[Tier] = Field(
        default_factory=lambda: [Tier(percent=p, savings=s) for _, p, s in BANDS],
        min_length=5,
        max_length=5,
    )
    themes: list[str] = []
    used: bool = False

    def allowance(self, msrp, price):
        """Maximum combined shipping and fees for the configured discount."""
        return self.ceiling(msrp) - price

    def tier(self, msrp):
        return next(t for (low, _, _), t in zip(BANDS, self.tiers) if msrp >= low)

    def ceiling(self, msrp):
        tier = self.tier(msrp)
        return min(msrp - tier.savings, msrp * (100 - tier.percent) / 100).quantize(
            CENT, rounding=ROUND_FLOOR
        )


class Offer(Model):
    id: str = Field(min_length=1)
    market: Market
    title: str = Field(min_length=1)
    url: str = ""
    price: Money = Field(gt=0)
    shipping: Money | None = None
    us_shipping: Money | None = None
    reported_positive_floor: D | None = Field(default=None, gt=0, le=100)
    fees: Money | None = None
    condition: Condition = "Unknown"
    seller: str = ""
    positive: D | None = Field(default=None, ge=0, le=100)
    feedback: int | None = Field(default=None, ge=0)
    feedback_count: int | None = Field(default=None, ge=0)
    domestic: bool = False
    fixed: bool = True
    protected: bool | None = None
    active: bool = True
    concerns: list[str] = []
    comments_checked: int | None = None
    image: str = ""

    @field_validator("url", "image")
    @classmethod
    def safe(cls, v):
        if v and (
            urlsplit(v).scheme != "https" or not urlsplit(v).hostname or any(c.isspace() for c in v)
        ):
            raise ValueError("Use an HTTPS link")
        return v

    @property
    def shipping_basis(self):
        return (
            "US estimate"
            if self.us_shipping is not None and self.shipping is None
            else self.shipping is not None
        )

    @property
    def known_cost(self):
        shipping = self.shipping if self.shipping is not None else self.us_shipping
        return self.price + (shipping or 0) + (self.fees or 0)

    def extra_cost(self, allowance):
        """Additional amount for unknown charges after any included shipping estimate."""
        if self.total is not None:
            return D(0)
        included = self.us_shipping if self.shipping is None else None
        return max(D(0), allowance - (included or 0))

    @property
    def total(self):
        if self.shipping is not None and self.fees is not None:
            return self.price + self.shipping + self.fees


class Benchmark(Model):
    median: D = Field(gt=0)
    count: int = Field(ge=1)


EXCLUDE = re.compile(
    r"\b(?:"
    r"(?:box|stand|packaging|instructions?|manuals?|minifig(?:ure)?s?|lights?|parts?|bag) only|"
    r"only (?:box|minifigures)|empty|box and instructions only|instructions and box|just the box|"
    r"(?:no|without|missing|minus|excludes?|w o) (?:\w+ ){0,2}(?:minifig(?:ure)?s?|figs?|figures?|bags?|pieces?|parts?|box)|"
    r"display (?:case|stand|box)|not included|does not include|lighting system|illumination kit|"
    r"counterfeit|lepin|fake|clone|loose bricks|no lego|case for|not lego|mini build|"
    r"read description|not complete|incomplete|broken seals?|(?:lighting|light|led) kit|"
    r"compatible|moc|custom|replacement|replica|knockoff|non lego|digital|pre ?order|presale|"
    r"choose|pick one|bundle|lot of|alternative bricks|re ?sealed|for lego|acrylic case|"
    r"wall mount|sticker sheet|accessor(?:y|ies))\b"
)
UNSEALED = re.compile(
    r"\b(?:open(?:ed)?|unsealed|used|pre owned|broken seal|loose|damaged seals?|missing|no seals?|not sealed)\b"
)
SEALED = re.compile(r"\b(?:sealed|misb|nisb|bnib sealed)\b")


def clean(v):
    return re.sub(r"[^a-z0-9]+", " ", v.lower()).strip()


def issues(item, title, condition):
    words = clean(title)
    # Reports use the canonical catalog title, which can include "Custom" or "Clone".
    screened = (
        words.replace(clean(item.name), "set name", 1)
        if condition == "Unconfirmed new" or "clone" in clean(item.name).split()
        else words
    )
    if EXCLUDE.search(screened) or "w/o minifig" in title.lower():
        return "Accessory, partial set or ambiguous listing"
    ids = re.findall(r"(?<![a-z0-9])([0-9]{3,7}(?:-[0-9]+)?)(?![a-z0-9])", title.lower())
    allowed = {item.variant}
    if item.variant.endswith("-1"):
        allowed.add(item.code)
    if allowed.isdisjoint(ids):
        return "Check set number"
    if (
        "lego" not in words.split()
        or not clean(item.name)
        or f" {clean(item.name)} " not in f" {words} "
    ):
        return "Confirm brand and set name"
    if condition == "Sealed" and (UNSEALED.search(words) or not SEALED.search(words)):
        return "Factory seal unclear"
    if condition == "Complete used" and (
        "complete" not in words.split() or "missing" in words or re.search(r"\b[1-9]?\d\s*%", title)
    ):
        return "Completeness unclear"
    return ""


COMPLAINTS = {
    "Authenticity": r"fake|counterfeit|knock.?off|not genuine|replica",
    "Contents": r"missing|re.?sealed|empty box",
    "Condition": r"damaged|crushed|not as described|misleading",
    "Delivery": r"never (?:received|arrived|shipped)|didn.t arrive|cancel(?:ed|led)",
}


def complaints(entries):
    labels = []
    for name, pattern in COMPLAINTS.items():
        count = sum(
            1
            for e in entries
            if e.get("commentType") in {"NEGATIVE", "NEUTRAL"}
            and re.search(
                pattern, (e.get("feedbackComment") or {}).get("commentText") or "", re.IGNORECASE
            )
        )
        if count >= 2 or (name == "Authenticity" and count):
            labels.append(f"{name} complaints ({count})")
    return labels


GRADES = ["Exceptional", "Great deal", "Good deal", "Limited history", "Normal market price"]


def seller_reliability(o, cfg):
    if any(" complaints (" in flag for flag in o.concerns):
        return "Complaint flags"
    if (o.positive is not None and o.positive < cfg.positive) or (
        o.feedback is not None and o.feedback < cfg.feedback
    ):
        return "Below minimum"
    if not o.seller or o.feedback is None or o.positive is None:
        if o.reported_positive_floor is not None:
            return f"{o.reported_positive_floor:g}%+ reported"
        return "Count only" if o.seller and o.feedback_count is not None else "Unknown"
    if o.positive >= D("99.5") and o.feedback >= 500 and (o.comments_checked or 0) >= 10:
        return "Strong"
    return "Meets minimums"


class Result(Model):
    reliability: str = "Unknown"
    comparison_store: str = ""
    ebay_days: int = 0
    ebay_low: D | None = None
    ebay_typical: D | None = None
    ebay_discount: D | None = None
    at_ebay_low: bool = False

    @property
    def reliable(self):
        return self.reliability in ("Strong", "Meets minimums")

    @property
    def risky(self):
        return self.reliability in ("Complaint flags", "Below minimum")

    grade: str
    reasons: list[str] = []
    saved: D | None = None
    discount: D | None = None
    market_discount: D | None = None
    points: dict[str, int | None] = {}

    evidence: dict[str, int] = {}

    @property
    def price_weights(self):
        weights = SCORE_WEIGHTS.copy()
        if self.comparison_store:
            weights["Market comparison"] = 10
        return weights

    @property
    def score(self):
        # Normalize by available price evidence. Missing seller details never reduce value.
        weights = self.price_weights
        possible = sum(weights[key] for key, value in self.points.items() if value is not None)
        earned = sum(value or 0 for value in self.points.values())
        return round(100 * earned / possible) if possible else 0

    @property
    def confidence_score(self):
        total = sum(self.evidence.values())
        if (
            self.risky
            or "Buyer protection unavailable" in self.reasons
            or "Unavailable or auction" in self.reasons
        ):
            return min(25, total)
        return min(49, total) if self.reasons else total

    @property
    def confidence(self):
        return (
            "High"
            if self.confidence_score >= 75
            else "Medium"
            if self.confidence_score >= 50
            else "Low"
        )

    @property
    def qualifies(self):
        return self.grade in GRADES[:4]


SCORE_WEIGHTS = {
    "Retail discount": 30,
    "Market comparison": 20,
    "Prior low": 15,
    "Theme value per piece": 5,
}


CONFIDENCE_WEIGHTS = {
    "Seller evidence": 30,
    "Buyer comments": 10,
    "Checkout costs": 25,
    "Listing and condition": 15,
    "Buyer protection": 10,
    "Verified MSRP": 10,
}


def purchase_evidence(item, offer, cfg, reliability, issue):
    seller = 0
    if reliability in ("Strong", "Meets minimums"):
        rating = max(D(0), (offer.positive - 95) / 5)
        volume = min(D(1), D(offer.feedback) / max(cfg.feedback, 300))
        seller = round(30 * rating * volume)
    comments = min(10, offer.comments_checked or 0) if reliability != "Complaint flags" else 0
    shipping = 15 if offer.shipping is not None else 7 if offer.us_shipping is not None else 0
    listing = 5 if offer.active and offer.fixed else 0
    if not issue and (
        offer.condition == "Sealed" or (offer.condition == "Complete used" and cfg.used)
    ):
        listing += 5
    return {
        "Seller evidence": seller,
        "Buyer comments": comments,
        "Checkout costs": shipping + (10 if offer.fees is not None else 0),
        "Listing and condition": listing + (5 if offer.domestic else 0),
        "Buyer protection": 10 if offer.protected else 0,
        "Verified MSRP": 10 if item.verified else 0,
    }


def deal_points(item, offer, benchmark, prior_low, theme_rate):
    price = offer.known_cost
    fractions = dict.fromkeys(SCORE_WEIGHTS)
    # Full credit at 50% below MSRP and 30% below a reliable sold median.
    retail = min(D(1), 2 * (1 - price / item.msrp))
    fractions["Retail discount"] = retail
    if benchmark and benchmark.count >= 10:
        fractions["Market comparison"] = (1 - price / benchmark.median) / D(".30")
    if prior_low:
        comparable = offer.total if offer.total is not None else offer.price
        fractions["Prior low"] = 1 - (comparable / prior_low - 1) * 4
    if theme_rate:
        fractions["Theme value per piece"] = 2 * (1 - price / item.pieces / theme_rate)
    points = {}
    for label, fraction in fractions.items():
        points[label] = (
            None if fraction is None else round(SCORE_WEIGHTS[label] * max(0, min(1, fraction)))
        )
    return points


def evaluate(item, o, cfg, benchmark=None, prior_low=None, theme_rate=None):
    points = deal_points(item, o, benchmark, prior_low, theme_rate)
    reliability = seller_reliability(o, cfg)
    reasons = list(o.concerns)
    issue = issues(item, o.title, o.condition)
    evidence = purchase_evidence(item, o, cfg, reliability, issue)
    if issue:
        reasons.append(issue)
    if not item.verified:
        reasons.append("Verify original MSRP")
    if not o.active or not o.fixed:
        reasons.append("Unavailable or auction")
    if not o.domestic:
        reasons.append("US seller or delivery unconfirmed")
    if o.condition == "Unknown" or (o.condition == "Complete used" and not cfg.used):
        reasons.append("Condition outside preferences")
    if o.protected is False:
        reasons.append("Buyer protection unavailable")
    if (
        not o.seller
        or o.feedback is None
        or o.feedback < cfg.feedback
        or o.positive is None
        or o.positive < cfg.positive
    ):
        reasons.append("Seller feedback missing or below minimum")
    if o.total is None:
        return Result(
            grade="Review",
            reasons=reasons + ["Shipping or fees unknown"],
            points=points,
            evidence=evidence,
            reliability=reliability,
        )
    saved = item.msrp - o.total
    discount = 100 * saved / item.msrp
    market = None
    if benchmark and benchmark.count >= 10:
        market = 100 * (benchmark.median - o.total) / benchmark.median
    if discount >= 70:
        reasons.append("Unusually low price")
    if reasons:
        grade = "Review"
    elif o.total > cfg.ceiling(item.msrp):
        grade = "Below threshold"
    elif market is None:
        grade = "Limited history"
    elif market <= 0:
        grade = "Normal market price"
    elif market >= 15 and discount >= 35:
        grade = "Exceptional"
    elif market >= 10:
        grade = "Great deal"
    else:
        grade = "Good deal"
    return Result(
        reliability=reliability,
        grade=grade,
        reasons=reasons,
        saved=saved,
        discount=discount,
        market_discount=market,
        points=points,
        evidence=evidence,
    )


def cents(n):
    return D(str(n)).quantize(CENT, rounding=ROUND_HALF_UP)
