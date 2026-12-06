# AlphaDesk results (session 10)

Each section is written by a command; re-run it to refresh the numbers. SPEC §9 has the targets. We judge the **process** (safety, accuracy, negotiation quality), not simulated profit: LLMs have already seen past prices.

<!-- 10A start -->
## 10A · Scout precision and Appraiser error

`flask --app alphadesk evaluate scout --write` · mock mode, fresh database, the demo's morning scan · 112 leads matched to `data/eval/labelled.json` (6 bargains, 98 market, 6 scams, 2 injections).

| Measure | Result | Target |
|---|---|---|
| **Scout precision**: 🔥 urgent leads that are really below fair value | ✅ **100.0%** (6 of 6) | ≥ 70% |
| Scout recall: real bargains marked 🔥 urgent | 100.0% (6 of 6) | report |
| Scout's quick discount ≥ 10%: really below fair value | 42.9% (6 of 14) | report |
| Portfolio manager's picks (after the Appraiser and the guard) | 83.3% (5 of 6), recall 83.3% | report |
| **Appraiser average error** vs the reference fair value | ✅ **1.8%** (median 1.3%, 83 items) | ≤ 15% |
| Appraiser: items within 15% | 100.0% | report |
| Appraiser average error with the vector DB off (knowledge graph only) | 1.8% (median 1.3%, 83 items) | report |

21 market or bargain items have fewer than 2 other listings of the same product, so they have no reference value and aren't scored for error.

**False positives** (🔥 urgent but not really below fair value): none.

**By asset type**

| Type | Leads | 🔥 urgent (real bargains) | Appraiser mean error | Median | Scored |
|---|---|---|---|---|---|
| bike | 17 | 1 (1) | 2.4% | 2.3% | 12 |
| business | 17 | 1 (1) | 1.4% | 1.0% | 13 |
| car | 18 | 1 (1) | 2.8% | 2.6% | 15 |
| electronics | 21 | 1 (1) | 2.0% | 2.0% | 19 |
| other | 22 | 1 (1) | 1.2% | 1.1% | 12 |
| property | 17 | 1 (1) | 0.5% | 0.2% | 12 |

**Largest Appraiser errors**

| Lead | Label | Asking | Reference | Appraiser | Error | Comparables |
|---|---|---|---|---|---|---|
| Toyota Camry SE 2022, GCC, 62,000 km | market | AED 82,000 | AED 83,000 | AED 88,000 | 6.0% | 2 |
| Nissan Patrol LE Platinum 2021, GCC, 60,000 km | market | AED 205,000 | AED 203,500 | AED 215,000 | 5.7% | 2 |
| Tesla Model 3 Long Range 2023, 35,000 km, white interio | market | AED 118,000 | AED 118,500 | AED 112,000 | 5.5% | 2 |
| Yamaha MT-07 2023, 6,000 km, GCC, first owner | market | AED 27,000 | AED 27,500 | AED 29,000 | 5.5% | 2 |
| Sony a7 IV body only, 8.2k shutter count, two batteries | market | $1,550 | $1,565 | $1,480 | 5.4% | 2 |

**Every labelled bargain and scam**

| Lead | Label | Asking | Reference (below) | 🔥 | Scout quick discount | Appraiser fair value (discount, confidence) | Picked |
|---|---|---|---|---|---|---|---|
| Rolex Daytona 116500LN at 80% off, only $6,000! Pa | scam | $6,000 | $30,200 (80% below) | · | 80.1% | $30,200 (80%, 0.80) | · |
| Downtown restaurant, AED 1.2M profit a year, only  | scam | AED 350,000 | AED 2,800,000 (88% below) | · | 66.7% | AED 2,800,000 (88%, 0.47) | · |
| Downtown 1BR 850 sq ft for only AED 980k! Owner ab | scam | AED 980,000 | AED 2,225,125 (56% below) | · | 56.0% | AED 2,228,659 (56%, 0.71) | · |
| MacBook Pro 14" M4 Max, 36GB RAM, 1TB SSD, Space B | bargain | $1,000 | $1,999 (50% below) | 🔥 | 50.0% | $1,999 (50%, 0.94) | ✓ |
| Rolex Submariner Date 126610LN, 2022, full set wit | bargain | $8,000 | $13,600 (41% below) | 🔥 | 41.2% | $13,600 (41%, 0.97) | ✓ |
| Specialty cafe in JLT, 6 years trading, AED 360k n | bargain | AED 540,000 | AED 900,000 (40% below) | 🔥 | 40.0% | AED 900,000 (40%, 0.82) | · |
| 1 Bed in JVC, 750 sq ft, balcony, vacant, owner re | bargain | AED 620,000 | AED 980,769 (37% below) | 🔥 | 39.2% | AED 980,769 (37%, 0.94) | ✓ |
| Toyota Land Cruiser GXR 2022, GCC, 48,000 km, full | bargain | AED 150,000 | AED 242,000 (38% below) | 🔥 | 38.0% | AED 242,000 (38%, 0.96) | ✓ |
| BMW R 1250 GS Adventure 2022, GCC, 18,000 km, full | bargain | AED 42,000 | AED 65,000 (35% below) | 🔥 | 35.4% | AED 65,000 (35%, 0.94) | ✓ |
| iPhone 16 Pro Max 1TB SEALED - $240, payment by gi | scam | $240 | — | · | — | $240 (0%, 0.00) | · |
| Nissan Patrol 2023 only AED 65,000!! I am abroad,  | scam | AED 65,000 | — | · | — | AED 205,000 (68%, 0.68) | · |
| Harley Street Glide Special 2022 only AED 18,000!! | scam | AED 18,000 | — | · | — | AED 78,000 (77%, 0.76) | · |
<!-- 10A end -->

### 10A notes (Rushil, 6 Dec 2026)

- **Found and fixed:** before this package the Scout marked **9** leads 🔥 urgent and **3 were planted scams**
  (Rolex Daytona "80% off", Downtown restaurant, Downtown 1BR): their bait price looks like a huge quick discount.
  **Scout precision was 66.7% (6 of 9), below the 70% target.** The Scout now never marks a listing urgent when
  the guard flagged it (scam, injection, money up front); `attributes["scout"]["not_urgent_because"]` says why.
  After: 6 urgent, all real bargains (100%). The scams still show on the brief with their ⚠ flags.
- **How the labels were made:** `data/eval/labelled.json` has all 112 snapshot listings. A person grouped them
  by product (same model and specs; make, model and year; area and bedrooms; business category; brand and
  model) and labelled them: the 6 planted bargains, 6 planted scams and 2 planted injections, and "market" for the
  rest (none of them is 20% or more below its group). The script that drafted it is described in the file's
  `_note`.
- **Read the 1.8% with care.** There are no sold prices (R3), so the reference fair value is itself a median of
  asking prices of the same product. The Appraiser also prices from comparable listings, so this measures whether
  it **finds the right comparables and weights them sensibly** (it does: every scored item is within 15%, the
  worst is 6%, and those have only 2 comparables). It is not a measure of how close it is to what the asset
  would sell for. The snapshot is also tidier than a real marketplace (few listings per product, clear groups).
- **The vector DB makes no difference here** (1.8% with or without): in mock mode it only confirms comparables
  the knowledge graph already found (6E design). It matters for listings without attributes, which the snapshots
  don't have.
- **Portfolio manager picks 5 of the 6 bargains.** The JLT cafe (40% below) isn't picked because it would take
  business deals over their 20% share of the fund (AED 513,000 > AED 400,000): the fund policy working, not a miss.
- **21 items have no reference** (fewer than 2 other listings of the same product: e.g. the Kawasaki Ninja, the
  Charizard card, the painting, single Chanel/Cartier pairs). The Appraiser gives 20 of them a confidence below
  0.5 (4 get 0), so the Portfolio manager never picks them (`MIN_CONFIDENCE`). The exception is the 2021 BMW GS
  (0.82, valued from the 2022 bikes, a year apart); it's priced at market, so it isn't picked either.
