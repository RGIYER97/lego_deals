# LEGO Deal Finder

A local dashboard for comparing complete LEGO sets against US launch prices. Prices include quoted shipping and mandatory buyer fees before sales tax. You buy directly on the marketplace.

## Start on this Mac

Double-click **Open LEGO Deal Finder.command**. If the dashboard is already running, open [localhost on port 8517](http://127.0.0.1:8517). Close the Terminal process with Control-C when finished.

1. Try **Explore demo** for fictional prices, ratings and histories in a temporary in-memory database. Exit demo to return to your own data.
2. In **Settings**, save a five-digit US ZIP. The live eBay adapter sends this ZIP to eBay for destination pricing.
3. **Browse sets** starts with eight sourced examples. Pick a set, open a marketplace search and optionally save a target. The expanded comparison menu links to retailer, auction, local and Mercari searches. You can save eBay searches directly on eBay.
4. **Check a listing** works without API keys. Enter the listing title, URL, seller details and checkout quote yourself. Use zero for confirmed free shipping or no fees. Blank amounts trigger review. Verify the condition and recent buyer comments. For auctions, use your target less shipping and fees as a bid ceiling. Active bids stay outside the ranked results.
5. **Refresh listings** checks configured sources. The sidebar reports each source's last run. **Deals** ranks qualifying listings and offers a review queue, filters and sorting by score or delivered cost.
6. **Compare stores** combines recent listings with checkout quotes you enter for Amazon, Walmart, Target and LEGO. Use **Refresh this set** to check a set outside the scheduled rotation. Enter shipping and fees separately, including zero when confirmed free. Blank charges leave the delivered total unknown. Save a new quote to replace that retailer's previous price for the set. **eBay sold prices** opens a completed-sales search with the set number and condition keywords.
7. **Price history** shows lows, averages and first-to-latest changes over 30, 90 and 180 days. Each check contributes its lowest observed asking price for the selected set and condition. Item and delivered prices have separate charts. Trends require at least two observations. The app builds history locally from refreshes and saved quotes.

### Catalog

Use **Explore discounts** to find sets below US retail without a watchlist. Filter by theme, budget, discount and piece count, then open **More filters** for age, year, condition, store, savings and verification. The cheapest matching quote for each set appears first in order of percentage savings. Item prices exclude shipping and fees. Choose **Delivered total** to require a complete quote or **Verified launch MSRP only** to use confirmed original prices. Use **Check more matching sets** to price another batch from the filtered catalog.

Under **Browse sets**, choose **Add … releases** to save the current calendar year and nine previous years as your expanded catalog. The app uses your Brickset key and caches complete annual downloads for seven days. A retry reuses those downloads. You can also import a single year and optional theme under **Add or update sets**.

Filter by theme, year, piece count or builder age. Builder age includes sets with a known recommended minimum at or below that age. Sort by release year, theme, pieces, recommended age, retail price, name or number. Unknown ages appear last when sorting by age.

The [Brickset API](https://brickset.com/article/52664/api-version-3-documentation) import requires a US retail price, piece count and supported numeric set ID. Existing entries retain their prices and gain missing ages where available. Imported prices require a launch MSRP check before ranking. Confirm by saving a verified CSV row or enabling BrickEconomy enrichment.

Use **Browse sets → Add or update sets** to paste CSV using the catalog.csv header. The min_age column is optional. Use the original US price and a reference URL. Numeric IDs represent the first variant. Use a suffix such as -2 for other variants.

### Automatic sources

Copy .env.example to .env in this directory and fill only the keys you have. Restart Streamlit after changing keys. Local settings, quotes, history and watchlists are stored in data/deals.sqlite. Keep .env and data private. Use the sources subject to their access and retention terms.

| Source | Access and role |
|---|---|
| [eBay production access](https://developer.ebay.com/api-docs/buy/buy-requirements.html) | Supply a production client ID and secret with Browse and Feedback access. Sandbox IDs containing `-SBX-` disable live eBay requests. US fixed-price listings, item details, ZIP shipping, feedback percentage and score. Up to 50 buyer feedback entries for the past 180 days. Comments missing or inaccessible require review. |
| [Brick Owl](https://www.brickowl.com/api_docs) | Enable catalog ID lookup and availability. Sealed US lots with identifiable USD prices link to the seller's listing when available. Confirm seller details, shipping and fees at checkout. |
| [BrickLink](https://www.bricklink.com/v2/api/welcome.page) | Configure Store API OAuth 1 credentials and authorized IP where required. Uses the US seller six-month sold guide for single-unit records, separated by new/used. Open the BrickLink guide to inspect individual stores. |
| [BrickEconomy](https://www.brickeconomy.com/api-reference.aspx) | Optional API access for launch MSRP confirmation, retirement status and current new-value estimates. Existing verified launch prices take precedence. |
| [Brickset](https://brickset.com/article/52666) | Personal API key for catalog imports. |
| [Amazon via Brickset](https://brickset.com/feed/amazon/us) | With Brickset configured, refresh checks US Bargain Watch discounts published in the past 24 hours. The latest report per matching set appears as a provisional new-set price. Verify the offer and condition on Amazon. Repeat checks of the same publication count once. |

The search checks up to 100 recent eBay results plus the first 100 price-sorted results for each of up to 25 watched and 10 rotating sets. It checks details on up to ten candidates per query. Brick Owl and BrickLink check watched sets plus up to 40 rotating sets. BrickEconomy updates up to 15 per run with a 90-record daily budget. These are sampled searches. Service-specific quotas and approvals apply. A failure in one source is shown in the sidebar. Failed live marketplace refreshes clear that source's current quotes. Unconfigured sources never make requests.

### Ranking and limitations

- Scores award up to 30 points for the retail discount, 25 for beating the sold median, 15 for seller feedback, 15 for proximity to the prior 180-day low, 10 for low shipping and fees and 5 for price per piece relative to the theme median. Missing factors earn zero. If charges are missing, the score uses item prices and confidence is low. Review flags take precedence over scores.
- Default bands are 35% and $10 below $50 MSRP, 30% and $15 from $50, 25% and $25 from $100, 25% and $50 from $200, and 20% and $100 from $400. Change both requirements in Settings.
- Default to factory-sealed listings from US sellers with 99% positive feedback and a score of 100+. The optional complete-used mode relies on seller claims. Review photographs, listing variations, missing pieces, feedback scale and buyer protection before purchasing.
- Exact number, name and LEGO brand evidence are required. Missing quotes, extreme discounts of 70% or more, suspicious title text, known protection exclusions and weak seller ratings go to review. A counterfeit complaint or repeated complaints in a category trigger review. Buyer comments are checked using keywords. Raw comment text is not stored.
- eBay uses the lowest quoted non-pickup shipping option and any additional fees reported. An absent additional-fees list is treated as no separately reported fee on domestic eBay purchases. Verify actual fees and delivery at checkout. Other live sources without a ZIP quote require manual checking.
- Ten or more comparable sales are needed to rank against the item-only median. Comparing delivered costs against that median is conservative. An exceptional deal saves 35% against MSRP and 15% against the median. Great saves 10% against the median. Good beats the median. Limited history qualifies on MSRP alone. Older than seven days invalidates the benchmark.
- Manual checks expire in 24 hours and automated quotes in five. The chart retains up to 180 days of observed matching prices, pruned during refresh. Conditions have separate histories.
- **Alerts** checks live offers for sets with at least 201 pieces priced at least 30% below US retail. The comparison uses the delivered total when available and labels item-only prices when shipping or fees are unknown. Imported retail references awaiting launch verification are marked in the alert. Watchlist targets narrow this rule. A match can trigger again after a further 5% drop or a price above the threshold followed by a new match. Catalog alerts also flag a lower offer from a different seller. Manual quotes and demo examples never issue alerts.

## Setup on another Mac

Use Python 3.11 or later. The local environment was tested with Python 3.14.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m streamlit run app.py --server.port=8517
```

## Four-hour refresh and notifications

Open **Alerts → Send test notification** to check macOS notification permissions. **Enable scheduled checks** installs a per-user LaunchAgent, runs immediately and schedules four-hour checks while logged in. The dashboard reads new results on the next interaction or reload. **Refresh listings** also sends alerts during manual checks. The same controls are available from the project folder.

```sh
.venv/bin/python tracker.py
.venv/bin/python schedule.py enable
.venv/bin/python schedule.py check
```

Run `.venv/bin/python schedule.py disable` to unload and remove the agent. Logs appear under data/. Disable before moving the project. This project makes no purchases.

## Offline checks

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
```

Tests use synthetic responses and 100 manually labeled example titles. Verify each authorized source with a small watchlist against actual checkout quotes before relying on automatic results.
