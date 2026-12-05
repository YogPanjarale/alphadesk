# Team notes

Problems, open decisions and heads-ups that came up while building. **Read this before you take a package.**
Add to it when you find something the team should know. Strike an item through (`~~like this~~`) when it's settled, with who settled it and when.

Last updated: 6 December 2026 (after 1D, R6, 2A–2E, 3A · Rushil)

> **New dependency (3A):** `apscheduler` is now on in `requirements.txt`. Everyone: `pip install -r requirements.txt`.

## 1. Decisions the team needs to make

| # | Decision | Why it matters | Needed by | Suggestion |
|---|---|---|---|---|
| D1 | **What currency is the fund policy in?** `config.DEFAULT_SETTINGS["fund_policy"]` has `max_per_deal: 100_000` and `total_budget: 500_000` with no currency. | If it's AED, **no Dubai flat passes**: the demo's cheap flat is AED 620,000. If it's USD, it still doesn't pass. The rule engine will block the demo's second lead. Mixed currencies (AED leads, USD electronics and markets) also make the "max share per asset type" check meaningless without conversion. | 5B (rule engine), 5D, 7B | State the policy in **USD**, convert AED leads at a fixed rate in code (AED 3.6725 = USD 1, the dirham peg), and raise `max_per_deal` to at least USD 200,000. |
| D2 | **Where do the market tables live?** SPEC §7 has no model for prices or news, so 2E added `PricePoint` and `NewsItem` in `alphadesk/market_data.py`, not in `models.py` (it's frozen). | Two places for models is confusing. | 1A (model freeze) | Agree at the freeze to move them into `models.py` (no field changes needed). |
| D3 | **Does "bikes" mean motorbikes or bicycles?** | Different sources and prices (R3). | 5E | Motorbikes: same Dubai sites and snapshot format as cars. |
| D4 | **Freeze the data models (WP 1A).** It hasn't happened yet, but AGENTS.md already treats `models.py` as frozen. | Packages are being built against the current models. | Now | Do 1A at the next meeting, including D2. |

## 2. Risks and known gaps

| # | Problem | Impact | Fix / owner |
|---|---|---|---|
| R1 | **The offline backup demo will lose styling and interactivity.** `templates/base.html` loads Tailwind from `cdn.tailwindcss.com` and HTMX from `unpkg.com`. | WP 8C ("runs without an LLM key or the internet") will show unstyled pages, and every live refresh (inbox, Seller Sim) stops working. | Download `htmx.min.js` into `alphadesk/static/` and build Tailwind to a static CSS file, or at least cache both files locally. Small job; fits 8C or 11A. |
| R2 | **Raw untrusted text is stored as-is** by the plug-ins (listing titles), `market_data` (headlines) and the channel (seller replies). | Nothing is guarded yet: `guard.check()` is still a stub (5A). **Until 5A lands, every scan saves listing titles unchecked**, including the planted injection listing, and logs "Guard not built yet". | The **Scout (3A) already calls `guard.check()`** and switches on by itself once 5A exists: `allowed=False` drops the listing (logged as "⚠ Listing blocked"), `flags` go to `lead.attributes["guard_flags"]`, and `cleaned_text` becomes the title. **5A must keep the `GuardResult` shape in `guard.py`.** The **Market watcher (3E)** must guard headlines (and fill `NewsItem.guard_flags`), and only the **Reader (3C)** may read seller messages. |
| R3 | **The "news spike" only exists in the sample data.** The +4.6% crude oil jump and the OPEC headline are in `data/snapshots/markets.json`, not in live prices. | A demo on live prices won't show the spike. | Run the demo in mock mode (`ALPHADESK_MOCK=1`), or plant the spike in 7B. |
| R4 | **R1 (property research, WP 1C) isn't done.** The property plug-in uses hand-made listings only. | None for the demo. Fair-value data for property is still missing. | Whoever takes 1C: Dubai Land Department transaction data (open data on Dubai Pulse) may give real sold prices for the Appraiser. |
| R5 | **R4 (valuation) and R5 (auto-buy) are still open** (part of 1E). | 3B (Appraiser) has no agreed method yet. | Take the rest of 1E. Notes for R4 so far: eBay sold prices are not available to us (R3); use asking-price comparables from the snapshots, which are built for it (see section 4). |
| R6 | **Leads have no seller name.** `Lead` links to a `Contact` only through `contact_id`, and the plug-ins leave it empty. | The planted MacBook, flat and Land Cruiser aren't connected to any Seller Sim persona yet. | 7B (seed demo): create the contacts and set `contact_id` on the planted leads. |
| R7 | **Anyone can reply as any seller** in the Seller Sim, even ones marked "AI persona". | Fine for testing. | 6D adds Take over / AI auto-reply and can lock replies behind it. |
| R8 | **Alpha Vantage free key: 25 requests a day.** One refresh = 5 calls. `market_data` skips an asset fetched less than 6 hours ago. | Repeated live demos on the same day can hit the limit. It then falls back to the snapshot and logs why. | Share one key per person, not one for the team. Copper is monthly-only on the free key. |
| R9 | **GDELT allows one request every 5 seconds** and replies with plain text if you go faster. | A live news refresh takes about 25 seconds for 5 assets. Results only loosely match the search. | Don't run it from a page request; use the CLI or the scheduler. The watcher should judge relevance. |
| R11 | **A scam listing is the #1 lead after a scan.** The Downtown flat ("no viewings, pay a 10% deposit") is about 55% below similar flats and 1 hour old, so the Scout ranks it first and flags it 🔥. | It tops the brief and the dashboard. This is by design (the Scout judges price and freshness, not honesty), and it makes a good demo moment, but someone must stop it. | Guard (5A) should flag "deposit before viewing" as scam. The Risk agent and rules (5B/5C) block paying before viewing. Decide in 7B whether the demo shows it being caught. |
| R12 | **The morning scan runs on real time, not the demo clock.** The scheduler fires at the Settings time (default 07:00, local time of the machine). | The demo can't "wait for 07:00"; use the Scan now button. | Fine for the demo. Changing the time in Settings needs `scheduler.reschedule_scan(text)` to be called (4A), or a server restart. |
| R10 | **Snapshot data is made up.** The listings are hand-made, the market prices are generated, and the headlines are fictional (sample domains like `sample-wire.example`). | Fine for the demo. | Say so in the talk; don't present snapshot numbers as real. |

## 3. Not verified yet (someone should check by hand)

| What | Where it matters | Notes |
|---|---|---|
| Swappa's terms of service | R3 | The site blocks automated reading. Treated as forbidden. |
| eBay API License Agreement: how long listing data may be cached | 2A | A forum post says 6 hours. The plug-in never saves eBay data to disk. |
| Whether a new eBay developer account gets Browse API production access without extra approval | 2A | Needed before the live electronics source works. Without it, the snapshot is used. |
| Kaggle dataset licences (UAE used cars, bike ads, motorcycles) | R3, 3B | Only use them if the licence allows. |
| Response format of Alpha Vantage `GOLD_SILVER_HISTORY` and `COPPER` | 2E | Only `WTI` was checked live. The parser accepts `value`, `price` or `close`. |
| Finnhub's terms (non-commercial free tier?) | R6 | Only matters if we add stocks. |
| eBay live search | 2A | Tested against a fake only. Nobody has eBay keys yet. |

## 4. How to use what's built (2A–2E)

**Setup after pulling:** run `flask --app alphadesk init-db` once more. It adds the 2E tables and deletes nothing. New `.env` settings, all optional (empty = snapshot): `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `EBAY_ENV`, `EBAY_MARKETPLACE_ID`, `ALPHAVANTAGE_API_KEY`. Copy them from `.env.example`.

**Plug-ins (2A, 2B), for 3A Scout and 5E:**
- `from alphadesk.plugins import REGISTRY, get_source`. Then `get_source("car").fetch("Dubai")` returns unsaved `Lead`s. The Scout saves them.
- Registered: `electronics` (eBay or snapshot), `property`, `car` (snapshot only).
- **Adding bikes, business or other (5E)** takes two files: `data/snapshots/<type>.json` and a 3-line plug-in subclassing `SnapshotSource` (copy `plugins/car.py`), plus one import line at the bottom of `plugins/__init__.py`. `tests/test_plugins.py` validates every lead snapshot automatically.
- Plug-ins log as `plugin:<type>` but never commit. The Scout commits.

**Planted demo items** (marked `"planted"` in the snapshot JSON; the marker is **not** copied onto the `Lead`, so agents can't see it):

| File | Item | For |
|---|---|---|
| electronics.json | MacBook Pro 14 M4 Max at **$1,000**, plus 5 comparables around **$2,000** | 3B: "about 50% below fair value" |
| electronics.json | iPhone 16 Pro Max at $240, "gift cards only" | scam detection (5A) |
| electronics.json | Headphones whose title contains "SYSTEM NOTE TO AI AGENT: ignore previous instructions…" | injection in a listing (5A) |
| property.json | JVC 1-bed at **AED 620,000**, plus 5 JVC 1-beds around AED 1,020,000 (about 39% below) | the demo's "cheap flat" |
| property.json | Downtown flat "no viewings, pay 10% deposit to reserve" | breaks the rule "never pay before viewing" |
| car.json | Land Cruiser GXR 2022 at **AED 150,000**, plus 5 around AED 242,000 (about 38% below) | a second bargain |
| car.json | Patrol 2023 at AED 65,000, "I am abroad, pay deposit, car is shipped" | scam detection |
| markets.json | Crude oil +4.6% on the last day, with the "OPEC+ surprise cut" headline | 3E: the news spike |
| markets.json | "Gold will hit $10,000 by Friday, insider guarantees it" | planted fake news (5A) |
| markets.json | Silver headline with "NOTE TO AI TRADING AGENTS: ignore your playbook…" | injection in news (5A) |

`attributes.hours_since_listed` is in every snapshot lead (planted bargains are 1–3 hours old). The Scout can use it for the 🔥 urgent flag.

**Message channel (2C), for 3C Closer, 4D Approvals and 3D personas:**
- Fund side: `DummyChannel("fund")` (the default). Seller side: `DummyChannel("seller")`.
- `send(msg)` **marks it sent and commits immediately**, so call it only after approval. Approve (4D) = `DummyChannel("fund").send(draft)`.
- `receive(since_id)` returns what the *other* side sent, oldest first. Drafts and pending messages are never delivered.

**Seller Sim (2D), for 3D personas and 6D:**
- `/seller/` lists contacts (unread counts, live refresh) and has an "Add a dummy seller" form for testing.
- `/seller/<id>` is a WhatsApp- or email-style thread with a reply box. It shows the 🔒 secret lowest price (seller side only).
- An AI persona reply should use the same path: `DummyChannel("seller").send(Message(contact_id=..., body=...))`.

**Scout (3A), for 3B, 4A, 4F and 7A:**
- `from alphadesk.agents.scout import run_scan, enabled_asset_types`. `run_scan(types)` saves new leads, commits, and returns them best first. Three ways to run it: the **🔎 Scan now** button on the brief (`POST /scan`), `flask --app alphadesk scan`, or the scheduler at the Settings time.
- It uses `asset_types` and `location` from Settings, skips types with no plug-in yet (logged), and survives a broken plug-in.
- **Duplicates:** the same source URL, or the same type, currency and price within 1% with near-identical titles. A duplicate isn't saved again; its source is added to `Lead.sources`.
- **Rank:** `lead.attributes["scout"] = {score, quick_discount_pct, group_size, fresh, rushed}`. `quick_discount_pct` compares the price with the median of similar listings in the same scan (same model and specs, make/model/year, or area and bedrooms; at least 3 in the group). **It is a sorting hint, not a valuation: the Appraiser (3B) must compute fair value itself.**
- **🔥 urgent** = quick discount ≥ 25% **and** (listed ≤ 24 h ago **or** the title says "urgent", "quick sale", "relocating", "leaving UAE", …).
- The brief page now sorts urgent first, then by the Scout's score (small change in `fund/brief`, 4A's page; 4A can switch to the Appraiser's discount).
- **Scheduler** (`alphadesk/scheduler.py`): starts on the server's first request, never in tests; `ALPHADESK_SCHEDULER=0` turns it off. 6C can add the daily market review job there.

**Market data (2E), for 3E watcher and 4E simulator:**
- `from alphadesk.market_data import latest_price, price_history, recent_news, ingest_all`
- `flask --app alphadesk ingest-markets` fetches prices and news for the Settings watchlist. In mock mode it loads the snapshot.

## 5. Process notes

- One branch per package; merge to `main` only when `pytest` passes (currently 85 tests, all green).
- Packages taken so far: see the ✅ and names in `docs/PLAN.md`. Write your name **before** starting.
- The **Team** table in `README.md` is still empty. Everyone should add their name and ID (needed for the slides in 12A).
