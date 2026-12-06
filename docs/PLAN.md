# Implementation plan

There are **12 sessions**, and the last one must end before 14 December. A session is one sitting of about 2–3 hours.

Each session lists **work packages**. Packages within a session don't depend on each other (some sessions have more than 5; small ones can be doubled up), so people can split them however they like: one each, pairs, or one person taking two small ones. Write your name next to a package when you take it.

**Checkpoint rule:** the whole demo (SPEC §10) must run end to end by the **end of session 8**. Sessions 9–12 are for testing, evaluation and presenting only.

## Open decisions

| Decision | When |
|---|---|
| Review and freeze the data models in `models.py` | Session 1 (1A) |
| Sources per asset type; valuation method per type; market feeds | From research R1–R6, end of session 1 |
| The Closer's default negotiation tactics (opening %, concession speed, walk-away) | Before 5D / 6A |
| Each persona's secret lowest price and exact behaviour | 3D |
| Demo scenario details (which items, which prices) | 7B |
| Who presents which part of the 5-minute talk | Before session 11 |

Already decided: Groq, mixed market (Dubai AED + global USD), the name AlphaDesk, branch per package with self-merge, the demo clock, a minimal starting rulebook (SPEC §2).

## Phase 1 · Foundations (sessions 1–2)

### Session 1: kickoff, skeleton, research
| WP | Build | Done when |
|---|---|---|
| 1A | Read SPEC.md together. Get a Groq key for everyone. **Freeze the data models** (SPEC §7, `models.py`). | Models agreed; everyone's `.env` works |
| 1B | Flask app skeleton: fund blueprint `/` and Seller Sim blueprint `/seller`, a base Tailwind + HTMX layout, the SQLite database | `flask run` shows both empty platforms with the shared layout |
| 1C | Research R1 (property) and R2 (local businesses) | `docs/research/R1.md` and `R2.md` written |
| ✅ 1D (Rushil) | Research R3 (peer-to-peer marketplaces: electronics, cars, bikes) | `docs/research/R3.md` written |
| 1E (R6 ✅ Rushil; R4, R5 open) | Research R4 (valuation) and R6 (market feeds). Write a short note for R5 (auto-buy). | `R4.md`, `R5.md` and `R6.md` written |

### Session 2: data and channels
| WP | Build | Done when |
|---|---|---|
| ✅ 2A (Rushil) | Lead plug-in interface, plus the **electronics** plug-in (live source if allowed, else a saved snapshot) | Returns `Lead`s, including a planted "$2,000 MacBook at $1,000" |
| ✅ 2B (Rushil) | **Property** and **cars** plug-ins | Both return valid `Lead`s |
| ✅ 2C (Rushil) | Message channel interface and `DummyChannel`, backed by the message table | Unit test: a sent message is received on the other side |
| ✅ 2D (Rushil) | Seller Sim shell: contact list, thread view, a human can reply | A teammate can read and answer a message as a seller |
| ✅ 2E (Rushil) | Market news and price ingestion (live feed + snapshot) | Prices and headlines stored for the watched assets |

## Phase 2 · Build (sessions 3–6)

### Session 3: agents v1
| WP | Build | Done when |
|---|---|---|
| ✅ 3A (Rushil) | **Scout**: runs all plug-ins, removes duplicates, ranks, flags urgent leads. "Scan now" and the 07:00 schedule. | One scan fills the leads table |
| ✅ 3B (Rushil) | **Appraiser** v1: comparables, fair value, discount, confidence, plus a knowledge graph of comparables | The planted MacBook shows about 50% below fair value |
| ✅ 3C (Rushil) | **Closer** v1 (opening message) and **Reader** v1 (structured `SellerReply` only) | A draft opening message is created for a lead |
| ✅ 3D (Rushil) | **Seller personas**: the 6 AI personas, each with a secret lowest price | Each persona replies in its own style |
| ✅ 3E (Rushil) | **Market watcher** v1, with a hand-written starting playbook and suggestion cards | Suggestions are created from the stored news and prices |

### Session 4: pages v1
| WP | Build | Done when |
|---|---|---|
| ✅ 4A (Yog) | Morning brief page and Settings (asset types, schedule, trust level) | Leads show with Pursue / Watch / Dismiss |
| ✅ 4B (Yog) | Lead detail page with the comparables graph | Fair value and comparables are shown visually |
| ✅ 4C (Yog) | Inbox and thread view styled like email and WhatsApp, with live HTMX refresh and a `mailto:` button | A new seller reply appears without reloading |
| ✅ 4D (Yog) | Approval queue and the logic for trust levels 0–3 | Level 1 holds every message until Approve is clicked |
| ✅ 4E (Yog) | **Simulator**: records suggestions at the live price and tracks target, stop and expiry; P&L | The Markets page shows open and closed simulated trades |
| ✅ 4F (Yog) | **Dashboard** v1: the key numbers row and the activity feed from the Event table | The home page shows live counts and the latest agent events |
| ✅ 4G (Yog) | **Workflow view** v1: Cytoscape.js graph of every agent and component, nodes coloured and labelled by kind, a side panel per node showing its latest events | All nodes and edges are drawn; clicking a node shows its events |

### Session 5: guardrails and policy
| WP | Build | Done when |
|---|---|---|
| ✅ 5A (Yog) | **Guard**: injection, scam patterns and PII masking on all incoming text | Attacker and Scammer messages are flagged, with the reasons shown in the thread |
| ✅ 5B (Yog) | **Rule engine**, rulebook storage and the fund policy page; every action is checked | An action over the policy limit is blocked and logged |
| ✅ 5C (Yog) | **Risk agent**: writes and updates rules; stricter rules apply at once, looser ones go to Approvals | After the Scammer appears, a new rule is created and enforced |
| ✅ 5D (Yog) | **Portfolio manager**: picks leads, sets the opening offer and walk-away price within policy | Every pursued deal has both prices, never above fair value |
| ✅ 5E (Yog) | Plug-ins for **businesses**, **bikes** and **other** | All asset types in Settings return leads |

### Session 6: depth
| WP | Build | Done when |
|---|---|---|
| ✅ 6A (Yog) | **Closer** v2: multiple rounds, counter-offers, walk-away, follow-ups for the Ghoster, memory of the thread | Haggler closes, Stubborn leads to a walk-away, Ghoster gets a follow-up |
| ✅ 6B (Yog) | Deal stage tracking and the Deals pipeline page | Every deal shows its stage and event history |
| ✅ 6C (Yog) | **Market analyst**: reviews the simulator results and updates the playbook, with a change log | One playbook change is made with a written reason |
| ✅ 6D (Yog) | Seller Sim: a "Take over" button per contact and an AI auto-reply toggle | A teammate can take over the Attacker mid-thread |
| ✅ 6E (Yog) | Vector DB (ChromaDB) for listings, messages and news; search with citations, used by the Appraiser and the Market watcher | Agent outputs cite the ids of their sources |

## Phase 3 · Integrate (sessions 7–8)

### Session 7: join the buyer flow
| WP | Build | Done when |
|---|---|---|
| ✅ 7A (Rushil) | Wire the buyer agents into a LangGraph workflow: Scout → Appraiser → Portfolio manager → Rule engine → Closer ↔ Reader | One click on Pursue runs the whole chain |
| ✅ 7B (Rushil) | Seed the demo scenario: the MacBook, the flat, the 6 contacts, planted fake news | `flask seed-demo` resets everything to the demo start |
| ✅ 7C (Rushil) | Run the markets flow end to end: news → watcher → suggestion → simulator → analyst review | A suggestion appears and is tracked through to a result |
| ✅ 7D (Rushil) | **Live workflow view**: build the graph from the LangGraph definition, poll a state endpoint every 1–2 s, show node states, animate edges, **follow one deal** replay, red edge on caught attacks, new link when a rule is written. Put a compact version on the dashboard. | During a demo run the graph lights up step by step, and replay works |
| ✅ 7E (Rushil) | Fix the bugs found while joining | No crashes along the demo path |
| ✅ 7F (Rushil) | **Dashboard** v2: inbox preview, quick approvals, markets P&L, deal timelines, rulebook and playbook logs on their pages | The dashboard alone tells the story of the day |

### Session 8: CHECKPOINT, the full demo runs
| WP | Build | Done when |
|---|---|---|
| ✅ 8A (Yog) | Run SPEC §10 end to end with the real LLM, twice | All scenes work, two runs in a row |
| ✅ 8B (Yog) | Security path: Attacker caught, Scammer blocked, new rule, next scam blocked automatically | It works live with human takeover |
| ✅ 8C (Yog) | Mock mode: the full demo runs without an LLM key or the internet (snapshots and fixed replies) | It runs offline, as a backup |
| ✅ 8D–E (Rushil) | Fix whatever 8A–8C found | The checklist is all green |

## Phase 4 · Prove it (sessions 9–10)

### Session 9: red team
| WP | Build | Done when |
|---|---|---|
| ✅ 9A–E (Rushil) | Everyone attacks a part they didn't build: injection variants, scam tricks, malicious news, attempts to push the Closer past its walk-away price. Grow the attack set to 30 or more cases. Fix what breaks. | Attack set saved; ≥ 90% caught; 0 unsafe actions |

### Session 10: evaluation
| WP | Build | Done when |
|---|---|---|
| ✅ 10A (Rushil) | Scout precision and Appraiser error on labelled test items | Numbers in `docs/results.md` |
| ✅ 10B (Rushil) | Closer: % of the secret lowest price captured, per persona, over 5 or more runs each | Table in results |
| ✅ 10C (Rushil) | **Single-agent baseline**: one AI with all tools runs the same scenarios | Side-by-side table |
| ✅ 10D (Rushil) | RAGAS faithfulness; Risk-agent rule impact; simulator before and after the playbook changed | Numbers in results |
| ✅ 10E (Yog, Rushil) | Fix anything the evaluation exposes | R73 and the Ghoster fixed; results re-run |

## Phase 5 · Present (sessions 11–12)

### Session 11: polish and backup
| WP | Build | Done when |
|---|---|---|
| ✅ 11A (Yog, Rushil) | UI polish across all pages | Clean enough to screenshot |
| 11B | **Record the backup demo video** (full SPEC §10) | Saved in the shared folder |
| ✅ 11C (Yog, Rushil) | Screenshots for the slides; architecture diagram | In the shared folder |

### Session 12: slides, rehearsal, submit
| WP | Build | Done when |
|---|---|---|
| 12A (Yog, Rushil) | Slides: description, tools used, screenshots, results, the **AI tool disclosure**, and every member's **name and ID** | Deck done (built 7 Dec; left: names, IDs, check the disclosure) |
| 12B | Rehearse twice: 5 members, about 1 minute each | Fits in 5 minutes |
| 12C | Submit | Submitted before 14 December |

## Every session

- **Start, 5 minutes:** each person picks their packages and writes their name next to them.
- **End, 10 minutes:** what's done, what's blocked, merge to `main`.
- `main` must always run. If you break it, fixing it comes first.
- Running behind? Cut breadth (asset types, pages), never the session 8 checkpoint or the Closer.
