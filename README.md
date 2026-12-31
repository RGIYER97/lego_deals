# LEGO Deal Finder

A local dashboard for comparing LEGO sets against US launch prices. Delivered totals include quoted shipping and mandatory buyer fees before sales tax. Reported prices need a checkout check. You buy directly on the marketplace.

## Start on this Mac

Double-click **Open LEGO Deal Finder.command**. If the dashboard is already running, open [localhost on port 8517](http://127.0.0.1:8517). Close the Terminal process with Control-C when finished.

1. Try **Explore demo** for fictional prices, ratings and histories in a temporary in-memory database. Exit demo to return to your own data.
2. In **Settings**, save a five-digit US ZIP. The live eBay adapter sends this ZIP to eBay for destination pricing.
3. **Browse sets** starts with eight sourced examples. Pick a set, open a marketplace search and optionally save a target. The expanded comparison menu links to retailer, auction, local and Mercari searches. You can save eBay searches directly on eBay.
4. **Check a listing** works without API keys. Enter the listing title, URL, seller details and checkout quote yourself. Use zero for confirmed free shipping or no fees. Blank amounts trigger review. Verify the condition and recent buyer comments. For auctions, use your target less shipping and fees as a bid ceiling. Active bids stay outside the ranked results.
5. **Refresh listings** checks configured sources. Open **Source status** in the sidebar to see each source’s last run. **Deals** ranks qualifying listings and offers a review queue, filters and sorting by score or delivered cost.
6. **Compare stores** combines recent listings with checkout quotes you enter for Amazon, Walmart, Target and LEGO. Use **Refresh this set** to check a set outside the scheduled rotation. Enter shipping and fees separately, including zero when confirmed free. Blank charges leave the delivered total unknown. Save a new quote to replace that retailer's previous price for the set. **eBay sold prices** opens a completed-sales search with the set number and condition keywords.
7. **Price history** shows lows, averages and first-to-latest changes over 30, 90 and 180 days. Each check contributes its lowest observed asking price for the selected set and condition. Item and delivered prices have separate charts. Trends require at least two observations. The app builds history locally from refreshes and saved quotes.

### Finding deals

**Deals → Top picks** shows all matching sets in one continuous grid. Photos load as you scroll. The price includes every known shipping charge and mandatory fee before tax. The card flags missing charges. Use **Delivered only** to require both. A retail price marked **Retail** still needs launch-price verification. Only **Best deals** requires the full set of qualifying checks.

- Search by name, number or theme. Combine **30%+ off** and **201+ pieces** to use the default size and discount cutoffs. **My thresholds** applies both your percentage and dollar minimums. Use **Filters** for specific stores, themes, seller minimums and verified launch prices.
- **Recommended** prioritizes qualifying offers, then the size and discount cutoffs above, then your savings thresholds, then deal quality, purchase confidence and larger savings. **Lowest price** picks the lowest known cost per set. Each sort and filter applies before grouping. Top picks excludes discounts of 70% or more, known buyer protection exclusions, flagged complaint patterns and known ratings below your minimums. Missing ratings can appear unless you select **Seller meets my minimums**. Use **Review queue** for flagged offers.
- **Compare** or **Details** shows one matching offer per store. Choose a store for its seller checks, charges and prior 30-day low when available. The low uses local observations for the same set and condition across stores, comparing item prices and delivered totals separately. Choose **Verify this listing** to enter confirmed details.
- The bookmark saves the set to **Watchlist**, where you can adjust alert targets. **Filters → Show set photos** controls catalog photos loaded by set number from Brickset. Check the seller’s own listing for condition.

### Adjust store preferences

Open **Settings → Store preferences**. The defaults include all stores and use the general allowances. No fan rating is required unless you set a minimum in a filter or alert rule.

- **Muted stores** removes a retailer from Top picks, discounted recommendations, watchlist matches, price comparisons used for ranking and alerts. Other eligible stores for the same set can still appear. The app keeps scanning and recording prices, so you can still inspect these stores in **Compare stores** or **Explore discounts**.
- **Stores with custom shipping and fee allowances** lets you replace the general estimate at specific retailers in the finder and alerts. For example, a $40 item with a $5 US shipping estimate and an $8 store allowance displays at $48. Confirmed shipping and fees are always included. A complete delivered quote gets no allowance. A $0 override keeps the reported cost. Remove the override to return to the general amount.
- **Preview store changes** compares the startup results and the number of sets matching your alert rules. It shows sets that would gain or lose a match, change price or switch stores. It leaves your settings, visit history and notifications unchanged. **Save store preferences** applies the choices to existing and future searches. Resetting a search keeps these store preferences.

### Brick Owl shipping

Brick Owl’s [availability API](https://www.brickowl.com/api_docs) filters lots by destination country but supplies no seller shipping charge. The [site terms](https://www.brickowl.com/terms) restrict scraping to the API. The finder never requests a quote from a seller or changes your cart.

- **For an exact price**, open **Compare stores**, choose the set, expand **Brick Owl shipping** and select the seller and lot. You can also open the shipping form from **Details** or **Compare** on a Brick Owl deal. Check shipping for one set at your ZIP on the linked listing. Enter zero for confirmed free shipping or no fees. Leave unknown fees blank. **Save shipping** updates known costs, scores and alert checks. Delivered targets require both charges.
- The quote stays on this device for up to 24 hours and applies only to a current listing with the same lot, seller, set, condition, URL, price and ZIP. **Compare stores** lets you update or remove it even if the deal leaves your results. The original item history stays intact.
- **For an estimate**, open **Settings → Store preferences → Brick Owl shipping estimate (%)**. Enter 50 to budget $15 for shipping on a $30 item, then preview or save the change. Zero disables this option by default. When shipping is unknown, Top picks, recommendations and alerts use the larger of this estimate and the applicable fixed allowance. Saving shipping replaces the percentage estimate. A separate fixed allowance can still cover missing fees. Estimates never count as confirmed delivery or change price history or deal scores.

### Compare several sets at once

Turn on **Compact table** in **Deals → Top picks** or the discounted views of **For you**. The table uses the same leading offer per set as the cards. Click a heading to sort, or use the main sort control to change how the leading offer is chosen. Open **Details** for the selected set to check other stores and seller evidence.

1. Select rows to total one copy of each set. The total and savings include any estimate you entered. Each quote is priced separately before tax. Combined shipping and cart promotions can change the actual total.
2. Use **Selected CSV** to download just those deals. The main **CSV** includes every filtered result in the finder’s sort order.
3. Under **Add selection to**, choose all watches, a named list or **Create a new list…**. Click **Watch selected**. Existing targets and other memberships stay intact. Changing which sets are displayed or their order can clear the selection.

Your view and filters stay available when you switch sidebar pages during a session. Save a search or update startup filters to keep Top picks filters after a reload. If you hide a set accidentally, use **Undo** on the confirmation or restore it later under **Hidden**.

### Personalize the finder

- **My collection** tracks sets, quantities and favorites on this device. Search by name or number, paste numbers, or preview a UTF-8 CSV with SetNumber and optional Quantity. Repeated rows add up. Importing replaces the quantity for matching sets and preserves other sets and favorites. You can also add individual sets from **Browse sets** or a deal’s details. **Export quantities** downloads just the numbers and counts.
- **Unsure of a set number?** saves possible matches for later confirmation. Use **Compare set photos** to load the candidate images from Brickset and select the correct set. A shared subject can guide recommendations while a match is pending. Only confirmed numbers count toward ownership, deal filters and alert exclusions.
- **For you** ranks recommendations locally using similar themes, distinctive words, piece counts, retail prices and favorites. Some interests, including botanicals and retro gaming, span themes. Each result explains the connection. **More like** limits the comparison to selected sets or pending interests. Choose discounted offers, matches for your startup filters or the full catalog. **Not for me** hides a suggestion until you restore it here. Owned and hidden sets stay out of recommendations.
- **Watchlist** supports named lists. Create a list, add sets in **Edit watchlist**, or choose lists while editing a set’s targets. Each set has a single pair of targets across all lists. Removing a member or deleting a list keeps its watches and targets. **Remove from watchlist** removes the watch from all lists. Change your alert selection before deleting its list.
- In **Deals → Filters**, select a list, toggle **Hide owned sets**, or set independent score minimums. **Saved searches → Use current filters at startup** saves your local starting view. **Reset** clears the limits and keeps owned sets hidden by default. **Restore startup filters** brings back the saved starting view. A deleted list in a saved search matches nothing until you change the filter.

### Find personal deals

- **For you → Best mix** rotates through interests so one subject cannot take over the first few places. Within each interest, the selected offer is ranked by similarity (45%), deal quality (35%) and purchase confidence (20%). **Most similar** uses similarity alone. Other sorts include **Lowest price**, **Fan rating** and **Purchase confidence**.
- Use **Matches my startup filters** to apply saved limits. A budget further narrows those results. **Missing charges ($)** lets you test the impact of shipping and fees. For incomplete quotes the card shows how much room remains under the pre-tax limit from your alert discount and dollar savings. Other alert checks, such as the seller and piece count, still apply.
- **New since last visit** and **Price drops** use the same comparison as Deals. **Mark all seen** clears badges across both views. **CSV** exports the visible offers in their current order.
- Choose a destination under **Save watches to** and select **Watch** on a card. Adding a watched set to another list keeps its other memberships and price targets.
- **Alerts → Smart alert rules → Recommended sets only** is optional. It uses the full recommendation pool and intersects it with your other alert rules, including any named list. Owned sets, possible matches awaiting confirmation and suggestions marked **Not for me** are excluded. Temporary filters, sorting and hidden deal cards have no effect on notifications. An empty profile produces no matches with this option on.

### Try a shipping and fee estimate

Enter **Missing charges ($)** on Top picks to see which offers stay below retail after checkout. For example, an $8 estimate changes a $30 listing with $4 known shipping and unknown fees to $42. The same estimate leaves a confirmed $34 delivered price unchanged. Enter zero to return to known costs only.

- Store-specific allowances in Settings take precedence. The estimate applies once per incomplete offer. When the price already includes a US shipping estimate, only the difference is added. For example, an $8 allowance adds $3 if a $5 shipping estimate is already included. Cards, budget and savings filters, price sorts and the comparison table use the adjusted cost. **Lowest price** can switch stores when the estimate changes. **Delivered only** always requires actual shipping and fee quotes.
- Saved searches remember this amount. CSV exports keep the estimate separate from reported costs. The checkout calculator starts with the estimate and lets you replace it for an individual quote.
- Price history, visit changes, seller checks, deal scores and store gaps use reported amounts. This browsing estimate never changes a stored quote or your notification rules. Set a separate **Alert allowance ($)** under **Smart alert rules** if you want a similar check for alerts.

### Price history, hidden sets and exports

- Select **Filters → At tracked low** to find prices that match or beat the lowest price observed on this Mac over the last 30 days. The badge requires at least two separate calendar dates of observations. It shows how many dates were tracked. Item prices and delivered totals have separate histories for each condition. Item lows exclude separately quoted charges and can change at checkout.
- Open **Compare** or **Details** and expand the price history to see the lowest recorded price by date across stores. The chart only includes dates with observations. You can save the tracked-low filter with your other search settings.
- Use the crossed-out eye on a card to hide the set for seven days, until you restore it, or until a comparable price drops. The last option uses the lowest known cost for the same set, condition and shipping and fee coverage across all eligible picks, including stores outside your filters. The next time you view Deals, a strictly lower comparable offer brings the set back. Open **Hidden** to restore a set anytime. Hiding affects Top picks, For you and saved search results. Your watchlist, alerts, history and other listing views stay intact.
- **CSV** downloads one row per visible set in display order, including the current visit filter. Blank charges mean unknown and zero means a quoted zero. The file includes the store, price comparison, verification status, seller information and listing link. Check times are in UTC.

### Store comparisons and saved searches

Open **Details** or **Compare** and choose **Include other stores outside my filters** when available. The extra rows show one discounted offer per additional store for the same advertised condition. These offers can exceed your price limit or miss the discount threshold. They still respect muted stores, seller checks, purchase confidence, shipping requirements and verified MSRP filters. They appear only in the comparison window.

- **Saved searches** saves a named copy of your Top picks filters and sort order locally. Select the name to apply it again. Counts show current matches, new sets or stores, and price drops. The visit tabs apply separately. Select **Replace an existing search with this name** to update a search. Removing a search keeps your watchlist and price history.
- **Biggest store gap** ranks picks by the dollar difference from the cheapest comparable offer at another store. Comparisons use all eligible discounted offers for that set, including stores outside your filters. The condition and available shipping and fee information must match. The same store appearing in several feeds counts once. Gaps based on incomplete charges can change at checkout.
- **Filters → Minimum savings vs. other stores ($)** accepts zero to include ties or a positive number to require a price advantage. Leave it empty to include sets with no comparison. **Compare** keeps competing offers visible when only the gap filter would exclude them.
- **Compare → Checkout calculator** estimates the pre-tax total, savings, and margin against your configured price ceiling. Enter the combined cost of missing charges only. Use zero when nothing else is due. The estimate stays separate from stored quotes, historical prices, scores and alerts.
- Open **Watch this set or edit price targets** in the comparison window to save item or delivered price targets. Existing alert thresholds still apply.

### Changes since your last visit

Open **Deals → Top picks** and select **New since last visit** for sets that joined the discounted picks or gained a store since the previous visit. **Price drops** shows sets with a lower price at the same store for the same condition and known charges. Repeated feed checks and duplicate reports at the same price do not count. A set can appear in both filters. The changed store appears on the card, and **Compare** shows the other stores too.

In **Price drops**, set **Minimum drop ($)** and choose **Largest $ drop** or **Largest % drop**. When multiple stores cut prices on one set, the leading offer reflects that choice. **Current sort** uses your existing Top picks order. Open the card to see the previous known cost, or export the results to get the previous cost and dollar and percentage drops.

This is a single-user local dashboard. Opening Top picks or a matching personalized deal feed in a fresh browser session, including a page reload, starts a visit. The first visit saves a starting point. Each subsequent visit compares with the previous one. The comparison stays fixed while you search, sort, navigate or use **Refresh listings**. The scheduled scanner and demo do not advance it. **Mark all seen** resets the comparison to all current picks, including those hidden by filters.

### Exploring discounts

Use **Explore discounts** to search below US retail without a watchlist. **Known cost** includes reported charges and US shipping estimates. **Item price** compares item amounts before separately identified charges. **Delivered total** requires a full quote. Filter by theme, budget, discount and piece count. Under **More filters**, set **Store** to eBay, Walmart, Target or another merchant. **Price source** filters by the site that reported the offer. Use **Verified launch MSRP only** for confirmed original prices. Filters apply before the app selects the cheapest match for each set. Use **Compare stores** to see competing offers or **Check more matching sets** to price another batch.

Leave **Unconfirmed new** selected to include price reports. The app matches these by set number and displays the catalog name. Verify the set, condition, seller, availability and final price at the linked site. Some reports include shipping. They can trigger a labeled price alert but cannot satisfy a delivered target, qualify for **Best deals** or appear under **Delivered total**.

Select **Within my discount thresholds before unknown charges** to keep offers whose known costs fit the configured percentage and dollar savings. **Room for fees** shows how much extra shipping and fees can cost in total before the listing exceeds the price ceiling. A negative number means the advertised price already exceeds it. The calculation uses the displayed US retail price, which may still need verification.

Choose **Inspect a match → Verify this listing** to bring the set, store, seller and reported price into the checker. Open the linked report and enter the actual marketplace URL, title, feedback and checkout terms. **Confirm original US MSRP** accepts a dated launch price reference without a subscription. Brick Owl feedback counts show volume only. The app skips out-of-stock lots and US dollar minimum orders or minimum average lot values above the single-set price.

### Catalog

Under **Browse sets**, choose **Add … releases** to save the current calendar year and nine previous years as your expanded catalog. The app uses your Brickset key and caches complete annual downloads for seven days. A retry reuses those downloads. You can also import a single year and optional theme under **Add or update sets**.

Filter by theme, year, piece count or builder age. Builder age includes sets with a known recommended minimum at or below that age. Sort by release year, fan rating, theme, pieces, recommended age, retail price, name or number. Unknown ages appear last when sorting by age.

The [Brickset API](https://brickset.com/article/52664/api-version-3-documentation) import requires a US retail price, piece count and supported numeric set ID. Existing entries retain their prices and gain missing ages where available. Imported prices require a launch MSRP check before ranking. Confirm with a dated price source in **Check a listing**, save a verified CSV row or enable optional paid BrickEconomy enrichment.

Use **Browse sets → Add or update sets** to paste CSV using the catalog.csv header. The min_age column is optional. Use the original US price and a reference URL. Numeric IDs represent the first variant. Use a suffix such as -2 for other variants.

### Automatic sources

If .env is missing, copy .env.example to .env in this directory and fill only the keys you have. Restart Streamlit after changing keys. Local settings, quotes, history and watchlists are stored in data/deals.sqlite. Keep .env and data private. Use the sources subject to their access and retention terms.

| Source | Access and role |
|---|---|
| [eBay production access](https://developer.ebay.com/api-docs/buy/buy-requirements.html) | Supply a production client ID and secret with Browse and Feedback access. Sandbox IDs containing `-SBX-` disable live eBay requests. US fixed-price listings, item details, ZIP shipping, feedback percentage and score. Up to 50 buyer feedback entries for the past 180 days. Comments missing or inaccessible require review. |
| [Brick Owl](https://www.brickowl.com/api_docs) | Enable catalog ID lookup and availability. Sealed US lots with identifiable USD prices link to the seller's listing when available. Confirm seller details, shipping and fees at checkout. |
| [BrickLink](https://www.bricklink.com/v2/api/welcome.page) | Configure Store API OAuth 1 credentials and authorized IP where required. Uses the US seller six-month sold guide for single-unit records, separated by new/used. Open the BrickLink guide to inspect individual stores. |
| [BrickEconomy](https://www.brickeconomy.com/api-reference.aspx) | Optional API access for launch MSRP confirmation, retirement status and current new-value estimates. Existing verified launch prices take precedence. |
| [Brickset](https://brickset.com/article/52666) | Personal API key for catalog imports. |
| [Amazon via Brickset](https://brickset.com/feed/amazon/us) | With Brickset configured, refresh checks US Bargain Watch discounts published in the past 24 hours. The latest report per matching set appears as a provisional new-set price. Verify the offer and condition on Amazon. Repeat checks of the same publication count once. |
| [LEGO US Sale](https://www.lego.com/en-us/categories/sales-and-deals) | Checks in-stock US dollar offers on the public sale page. The product link and SKU must match the catalog set. |
| [BrickDeals.us](https://www.brickdeals.us/) | Checks Amazon, Target, Walmart, Macy's, Scheels, Fleet Farm and HobbyTown separately. Target, Macy's and Scheels use validated Mavely referral links. Walmart offers link to the product ID. **Walmart reported** means the source explicitly lists Walmart.com as the seller. It adds no seller feedback points. Check availability and delivery for your ZIP. |
| [BrickFact](https://brickfact.com/retailer/walmart-com-55) | Public US pages for Walmart, Best Buy, LEGO and [eBay](https://brickfact.com/retailer/ebay-93). Featured prices link to the comparison page. Seller feedback and delivery still need confirmation. |
| [BrickDiscounts](https://brickdiscounts.com/) | Public LEGO and eBay deals across the linked US pages, up to 20 pages per refresh. eBay reports expire after six hours and LEGO reports after 24 hours. Works independently of eBay production access. |
| [Slickdeals](https://slickdeals.net/newsearch.php?q=lego&searcharea=deals&searchin=first&rss=1) | Public LEGO feed. Community reports can surface stores such as Target and Mercari when a post identifies them. There is no direct inventory scan for those stores. |
| [BrickPicker](https://brickpicker.com/developers/api) | Optional `BRICKPICKER_KEY` with retail API access. Checks in-stock Walmart prices for up to ten watched sets per run or one set via **Refresh this set**. |
| [r/legodeal](https://www.reddit.com/r/legodeal/new/) | Automatic checks require authorized Reddit API access. Set `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET` and `REDDIT_USERNAME` for the read-only feed. Without those, use **Explore discounts → Import an r/legodeal post** to save a title and full post URL locally. |

If a BrickDeals.us store fails, use **Retry failed store reports** in the sidebar. The retry checks only those failed stores and updates their prices without sending alerts. It leaves unrelated sources alone.

These public retailer pages need no keys. In **Explore discounts → More filters**, select a price source and a store to see its matches. BrickDeals.us prices expire 24 hours after the store page’s published update. LEGO and BrickFact timestamps record when the app read the page. A sale can have started earlier and the price may change at checkout. Reported prices can trigger item-price alerts but cannot satisfy a delivered target or qualify for **Best Deals** without verification.

Community feeds check posts from the past 24 hours for one catalog number and one US dollar price below retail. They skip ambiguous, expired and conditional offers when identified. Public pages and feeds can change format or go offline. A failed report source may leave its recent prices visible until they expire, but the failed check cannot trigger alerts from them.

The search checks up to 100 recent eBay results plus the first 100 price-sorted results for each of up to 25 watched and 10 rotating sets. It checks details on up to ten candidates per query. Brick Owl and BrickLink check watched sets plus up to 40 rotating sets. BrickEconomy updates up to 15 per run with a 90-record daily budget. These are sampled searches. Service-specific quotas and approvals apply. A failure in one source is shown in the sidebar. Failed live marketplace refreshes clear that source's current quotes. Unconfigured sources never make requests.

### Finding eBay deals without production keys

Start with **Deals → Top picks → Saved searches → Screened eBay lows**. This built-in search selects sets with at least 201 pieces and 30% off catalog retail that match the 98%+ seller feed and are at or below their prior eBay low. It orders them by savings against the median daily low. The settings are editable. **Reset** clears the filters.

Use **Refresh eBay reports** in the sidebar for a focused BrickDiscounts refresh. It updates public eBay and LEGO offers and checks up to eight due price histories. It respects your theme and watchlist settings and skips desktop alerts and other providers. The regular refresh still runs alerts.

**Deals → Top picks → Filters** includes three ways to narrow the results.

- **Shipping quoted or estimated** keeps offers with a shipping quote or an explicit US shipping estimate. BrickDiscounts includes estimated US shipping in its headline total. The app separates the item and shipping amounts and counts shipping once. Check the delivery price to your ZIP, buyer fees, condition and seller before buying. Only confirmed charges can satisfy **Delivered only**.
- **eBay · reported 98%+ sellers** requires the same set number and eBay listing ID on the [BrickDiscounts seller feed](https://brickdiscounts.com/lego-deals-on-ebay/). This source reports a minimum positive feedback percentage. It supplies no individual seller score or recent comments. These offers earn no seller points and cannot pass **Seller meets my minimums** on this evidence alone.
- **At or below prior eBay low** compares the reported amount including estimated shipping with the lowest prior daily asking price in a 90-day window. You can also require this under **Alerts → Smart alert rules**. This option limits alerts to qualifying eBay reports. Both comparisons use reported prices before any personal allowance.

Sort by **Below typical eBay price** to see the biggest percentage savings against the median daily low first. Open the offer’s details to see its chart, previous low, median and number of tracked dates. The history comes from [BrickDiscounts set pages](https://brickdiscounts.com/sets/43262/) and covers new, fixed-price eBay listings with estimated US shipping. Sales data takes priority for scoring. Without a sold benchmark, comparable eBay history can earn up to 10 market points at 20% below the median daily low.

The app checks up to eight due histories per refresh. Lookups send public set numbers. **Check eBay history** in the offer details can request a missing comparison. The local cache is checked at most once per day for successful results. Comparisons exclude today, require at least 14 observations and use only data updated within a week. These figures are separate from the local price log.

### Fan ratings

**Top picks** shows fan stars out of five for each rated set. Choose **Fan rating** to sort, or set **Minimum fan stars** under **Filters**. Zero includes unrated sets. Open **Compare** or **Details → Fan ratings** to see each source, date and vote count where supplied. The stars describe the LEGO set and stay separate from the seller and price scores.

- [Brickset](https://brickset.com/) supplies community averages and vote counts using your configured key. [Brick Insights](https://brickinsights.com/sets/21325-1) provides numeric reviews from LEGO fan sites such as True North Bricks, Brick Architect and The Brick Fan. The app matches the exact set variant, ignores retail reviews and unscored recommendations, and converts scores out of 100 to five stars.
- Each site contributes one equally weighted average. Direct Brickset ratings take priority over syndicated Brickset scores. A set can have a single source. **Unrated** means no numeric fan score is cached.
- A full price refresh checks one due Brickset year and up to four due Brick Insights sets, prioritizing watches and current offers. **Settings → Fan ratings → Refresh fan ratings** checks up to ten due years and twelve sets. **Check fan reviews** checks an individual set through Brick Insights. These lookups send release years to Brickset and set numbers to Brick Insights. The local cache refreshes after seven days for Brickset and four weeks for Brick Insights. Failed requests preserve previous scores.

### Deal quality and purchase confidence

You can filter or sort by either score. Open **Details** or **Compare** for a breakdown. Try a starting screen of 35+ quality and 30%+ discount. Leave minimum fan stars at zero to include unrated sets. It can still surface low-confidence leads. Check shipping, fees, condition and the seller before buying.

**Deal quality** divides the points earned by the maximum available for the price comparisons, scaled to 100. Missing comparisons are omitted. If retail is the only data point, a 30% discount earns 18 of 30 points, or 60/100. Known charges and reported US shipping estimates count.

| Price comparison | Maximum | How it works |
| --- | ---: | --- |
| Retail discount | 30 | Full credit at 50% off. Check provisional launch prices. |
| Market comparison | 20 | Full credit at 30% below the median of at least ten comparable sales. If unavailable, the median daily eBay low or a comparable rival offer carries up to 10 points at 20% below that price. |
| Prior low | 15 | Compares with the previous 180-day low for the same condition, using item prices when delivery is incomplete. |
| Theme value per piece | 5 | Compares cost per piece against the theme’s median retail cost per piece. |

**Purchase confidence** measures available evidence out of 100. Seller evidence contributes up to 30, recent buyer comments 10, shipping and fee information 25, listing and condition 15, buyer protection 10 and verified MSRP 10. The official LEGO sale feed gets 20 seller points for the identified storefront. Missing evidence earns zero. A review flag limits the score to 49. Risky sellers, unavailable listings, auctions and known buyer protection exclusions cap it at 25. High starts at 75 and Medium at 50. These scores are heuristics. The existing qualification rules still apply separately.

**Strong** requires your minimums, at least 99.5% positive feedback, a feedback score of 500 or more and at least ten recent buyer comments checked. **Meets minimums** confirms your numerical thresholds and a seller name. **Count only**, **LEGO direct** and **Unknown** do not establish feedback quality. **Complaint flags** and **Below minimum** exclude a seller from Top picks and alerts.

### Ranking and limitations

- Default bands are 35% and $10 below $50 MSRP, 30% and $15 from $50, 25% and $25 from $100, 25% and $50 from $200, and 20% and $100 from $400. Change both requirements in Settings.
- Default to factory-sealed listings from US sellers with 99% positive feedback and a score of 100+. The optional complete-used mode relies on seller claims. Review photographs, listing variations, missing pieces, feedback scale and buyer protection before purchasing.
- Exact number, name and LEGO brand evidence are required. Missing quotes, extreme discounts of 70% or more, suspicious title text, known protection exclusions and weak seller ratings go to review. A counterfeit complaint or repeated complaints in a category trigger review. Buyer comments are checked using keywords. Raw comment text is not stored.
- eBay uses the lowest quoted non-pickup shipping option and any additional fees reported. An absent additional-fees list is treated as no separately reported fee on domestic eBay purchases. Verify actual fees and delivery at checkout. Other live sources without a ZIP quote require manual checking.
- Ten or more comparable sales are needed to rank against the item-only median. Comparing delivered costs against that median is conservative. An exceptional deal saves 35% against MSRP and 15% against the median. Great saves 10% against the median. Good beats the median. Limited history qualifies on MSRP alone. BrickLink benchmarks expire after six hours.
- Manual checks, comparison prices and most feed reports expire in 24 hours. BrickDiscounts eBay reports expire in six hours. Direct marketplace quotes expire in five hours. The chart retains up to 180 days of observed matching prices, pruned during refresh. Conditions have separate histories.

### Watchlist progress

**Watchlist** compares your targets with recent live quotes. Filter by **Matches now**, **Price drop needed**, **Check rules** or **No recent offer**. Each card shows the closest applicable offer and lets you compare other stores or edit targets.

- A set can match either its item target or its delivered target. Both paths must also meet the smart alert rules. An incomplete quote cannot satisfy a delivered target.
- The required drop is the smallest item price reduction that meets both the selected target and your discount rules, assuming known charges and the alert allowance stay the same. The price ceiling rounds down to a cent. Conflicting rules, missing evidence and unconfirmed shipping are shown separately.
- Viewing a match never issues or resets a notification. Manual quotes, stale listings and offers excluded by the basic safety checks stay out of this view.

### Smart alerts

Open **Alerts → Smart alert rules**. The defaults are at least 201 pieces and 30% off. Change the minimum pieces, discount, dollar savings, deal quality, purchase confidence and fan stars. Owned sets are skipped by default. You can limit all alerts to one named list. Optionally require watched sets, confirmed delivered totals, sellers meeting your minimums or fully qualifying Best deals. **Current matches** previews saved rules against recent offers without sending or resetting notifications.

- **Preview without saving** compares the proposed rules with the saved rules using the same current offers. The summary counts distinct sets added and removed. The table shows matching offers, so a set may appear more than once. Previewing leaves saved settings, notifications and repeat-alert history untouched. Use **Save alert rules** to apply the changes.
- **Alert allowance ($)** defaults to zero. A custom store allowance takes precedence. Enter a reserve for uncertain shipping and fees. For a $60 item with $5 estimated US shipping, an $8 allowance raises the price used for the alert from $65 to $68. An explicit shipping quote is a known charge. A complete delivered quote gets no reserve.
- **Alert cost** applies the reserve to percentage and dollar savings checks, offer ranking and watchlist progress. **Room left** shows how much more the price can rise under those two savings rules. Item targets still use the item price. A reserve cannot establish delivery costs, improve confidence or create a price drop. Repeat alerts compare reported costs.
- Watchlist targets narrow these rules. Missing charges never satisfy a delivered target. Every known charge counts toward the discount. The alert labels incomplete quotes and unverified MSRP.
- A match can alert again after a further price drop (5% by default) or after an observed price above the limit returns to target. You can disable alerts for smaller price drops from a different seller on general catalog matches.
- Alerts skip known seller risks, discounts of 70% or more and explicit buyer protection exclusions. Manual quotes and demo examples never issue alerts.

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
