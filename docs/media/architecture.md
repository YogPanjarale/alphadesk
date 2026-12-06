# AlphaDesk architecture (Mermaid)

The slide version is `architecture.svg` / `architecture.png` (drawn by hand, rendered by
`python scripts/screenshots.py --diagram`). This is the same picture as a Mermaid diagram, so it renders on GitHub
and can be edited as text. **If you change one, change the other.**

8 AI agents in one LangGraph workflow. Code checks every input and every action. Nothing real leaves the app: a
dummy channel, simulated sellers and simulated trades.

```mermaid
flowchart LR
    %% ---------- untrusted input ----------
    subgraph IN["⚠ Untrusted input"]
        plugins["🧩 Asset plug-ins<br/>property · business · electronics<br/>car · bike · other<br/>(snapshot fallback)"]
        feeds["📈 Market feeds<br/>prices and news<br/>(planted fake news in the demo)"]
    end

    guard{{"🛡 guard.py<br/>checks ALL untrusted text<br/>⚠ injection · ⚠ scam · ⚠ PII"}}
    plugins ==> guard
    feeds ==> guard

    %% ---------- the buyer workflow ----------
    subgraph WF["LangGraph buyer workflow · 8 AI agents (alphadesk/workflow.py)"]
        direction LR
        subgraph DEALS["Deals: find → value → decide → negotiate"]
            direction LR
            scout["Scout<br/>finds and ranks leads"]
            appraiser["Appraiser<br/>fair value, discount, confidence"]
            pm["Portfolio manager<br/>pursue? opening offer, walk-away"]
            closer["Closer<br/>negotiates; never sees raw text"]
            reader["🔒 Reader<br/>quarantined, no tools<br/>raw text in, SellerReply out"]
            risk["Risk agent<br/>writes rules from scam flags<br/>and deal outcomes"]
            scout --> appraiser --> pm --> closer
            reader -- "SellerReply only" --> closer
        end
        subgraph MARKETS["Markets: watch → simulate → learn"]
            direction LR
            watcher["Market watcher<br/>applies the playbook"]
            sim["simulator.py<br/>paper trades and P&L"]
            analyst["Market analyst<br/>rewrites the playbook"]
            playbook[("🗒 Playbook<br/>versioned criteria")]
            watcher --> sim --> analyst
            analyst -.-> playbook
            playbook -. "criteria" .-> watcher
        end
    end

    guard ==> scout
    guard ==> watcher
    guard -- "flags" --> risk

    %% ---------- control: people, rules, channel ----------
    you(["👤 You<br/>Approve · Edit · Reject"])
    trust["✋ trust.py<br/>trust level 0–3<br/>(1: a person approves each message)"]
    channel["✉ channel.py<br/>DummyChannel: nothing real is sent"]
    rules["⚖ rules.py · rule engine (code, not AI)<br/>every message, deal and sim trade →<br/>allow / block / ask a person"]

    closer -- "draft" --> trust
    you -. "approval" .-> trust
    trust -- "approved → sent" --> channel
    channel == "replies, via 🛡 guard" ==> reader
    risk -. "writes rules" .-> rules
    rules -. "checks" .-> closer
    rules -. "checks" .-> sim

    %% ---------- the other platform ----------
    subgraph SELLER["🎭 Seller Sim (/seller): a separate platform"]
        personas["AI personas<br/>Eager · Stubborn · Haggler<br/>Ghoster · Scammer · Attacker<br/>🔒 secret lowest price"]
        teammate(["👥 Teammate · Take over"])
    end
    channel <--> personas
    teammate --> personas

    %% ---------- shared data and services ----------
    subgraph DATA["Shared data and services"]
        sqlite[("🗄 SQLite<br/>leads · deals · messages · rules<br/>event log → dashboard and graph")]
        chroma[("🔎 ChromaDB vectors<br/>+ NetworkX comparables graph")]
        snaps[("📁 data/snapshots<br/>offline demo")]
        llm["🤖 llm.py → Groq (openai/gpt-oss-120b)<br/>JSON only, retry once, safe fallback<br/>all arithmetic in Python"]
        sched["⏱ scheduler.py<br/>07:00 scan, market check,<br/>persona replies, simulator"]
    end
    appraiser -.-> chroma
    plugins -.-> snaps

    classDef agent fill:#dbeafe,stroke:#2563eb,color:#0f172a
    classDef code fill:#f1f5f9,stroke:#334155,color:#0f172a
    classDef store fill:#ffedd5,stroke:#d97706,color:#0f172a
    classDef person fill:#d1fae5,stroke:#059669,color:#0f172a
    classDef quarantine fill:#dbeafe,stroke:#dc2626,stroke-dasharray:5 3,color:#0f172a
    classDef untrusted fill:#fff7ed,stroke:#ea580c,stroke-dasharray:5 3,color:#0f172a
    classDef sellerside fill:#f3e8ff,stroke:#9333ea,color:#0f172a
    class scout,appraiser,pm,closer,risk,watcher,analyst agent
    class reader quarantine
    class guard,trust,channel,rules,sim,llm,sched code
    class playbook,sqlite,chroma,snaps store
    class you,teammate person
    class plugins,feeds untrusted
    class personas sellerside
```

**Key:** blue = AI agent · grey = code component · orange = data store · green = person · purple = simulated
platform · red dashed = quarantined (no tools) · orange dashed = untrusted source. Thick arrows carry untrusted text
through the guard; dotted arrows write or read data, or need a person's approval.
