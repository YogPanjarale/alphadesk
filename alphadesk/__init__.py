"""AlphaDesk: the deal desk of a mid-sized fund.  Run:  flask --app alphadesk run"""
import click
from flask import Flask

from .config import DEFAULT_SETTINGS, Config
from .models import Setting, db


def _sqlite_waits_instead_of_failing(dbapi_conn, _record) -> None:
    """SQLite allows one writer at a time. The scheduler jobs (negotiation, persona replies, simulator) and page
    requests write at the same moment, which raised "database is locked". WAL lets readers work while one
    connection writes, and busy_timeout makes a writer wait up to 30 s for the lock instead of failing at once."""
    import sqlite3

    if not isinstance(dbapi_conn, sqlite3.Connection):
        return
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA busy_timeout = 30000")
    cur.execute("PRAGMA journal_mode = WAL")  # a no-op ("memory") for in-memory test databases
    cur.execute("PRAGMA synchronous = NORMAL")  # safe with WAL, and faster
    cur.close()


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config:
        app.config.update(config)
    db.init_app(app)
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    if not event.contains(Engine, "connect", _sqlite_waits_instead_of_failing):
        event.listen(Engine, "connect", _sqlite_waits_instead_of_failing)

    from .fund import bp as fund_bp
    from .seller import bp as seller_bp

    app.register_blueprint(fund_bp)
    app.register_blueprint(seller_bp, url_prefix="/seller")

    from . import market_data  # WP 2E: its tables must be known before init-db / create_all

    market_data.register_cli(app)

    from . import vectors  # WP 6E: `flask --app alphadesk index` builds the vector search index

    vectors.register_cli(app)

    from . import scheduler  # WP 3A: morning scan at the time in Settings

    scheduler.init_app(app)

    from . import offline  # WP 8C: `flask --app alphadesk demo-offline` serves the offline backup demo

    offline.register_cli(app)

    from . import demo_check  # WP 8D–E: `flask --app alphadesk demo-check` plays SPEC §10 and prints PASS / FAIL

    demo_check.register_cli(app)

    from . import redteam  # WP 9A–E: `flask --app alphadesk red-team` runs the attack set and scores it

    redteam.register_cli(app)

    from . import evaluation  # WP 10A: `flask --app alphadesk evaluate scout` (session 10 numbers -> docs/results.md)

    evaluation.register_cli(app)

    @app.cli.command("scan")
    def scan():
        """Run the Scout and the Appraiser once now, like the "Scan now" button (WP 3A, 3B)."""
        from .pipeline import morning_scan

        new = morning_scan()
        print(f"{len(new)} new leads, {sum(lead.urgent for lead in new)} urgent.")

    @app.cli.command("watch-markets")
    @click.option("--follow", is_flag=True, help="Then keep tracking the simulator until every position has a "
                                                 "result and the Market analyst reviewed it (WP 7C).")
    @click.option("--no-fetch", is_flag=True, help="Use the stored prices and news (no fetching).")
    def watch_markets(follow, no_fetch):
        """Fetch prices and news, then let the Market watcher apply the playbook (WP 3E). Runs the workflow's
        markets path: market data -> watcher -> simulator -> analyst (WP 7C)."""
        import time

        from .models import Suggestion
        from .pipeline import market_watch, track_markets
        from .simulator import seconds_per_day

        new = market_watch(ingest=not no_fetch)
        for s in new:
            print(f"  {s.side.upper():4} {s.asset}: entry {s.entry:,}, target {s.target:,}, stop {s.stop:,} "
                  f"({s.confidence:.0%}) -> /markets/suggestions/{s.id}")
        print(f"{len(new)} new suggestion(s).")
        if not follow:
            return
        tick = max(min(seconds_per_day() / 3, 60), 1)
        print(f"Following the simulator every {tick:g} s (Ctrl+C to stop)...")
        while Suggestion.query.filter_by(sim_status="open").first() is not None:
            time.sleep(tick)
            result = track_markets()
            for s in result["closed"]:
                print(f"  closed: {s.side.upper()} {s.asset} -> {s.sim_status}, P&L {s.pnl or 0:+,.2f} USD (simulated)")
            for c in result["changes"]:
                print(f"  playbook: {c.asset} {c.trigger} is now v{c.version}. {c.reason}")
        print("Every position has a result.")

    @app.cli.command("persona-replies")
    def persona_replies():
        """Every AI seller persona with an unanswered fund message replies once (WP 3D)."""
        from .agents.personas import respond, waiting_contacts

        sent = [m for m in (respond(c) for c in waiting_contacts()) if m is not None]
        print(f"{len(sent)} persona replies sent.")

    @app.cli.command("appraise")
    def appraise():
        """Value every lead again, e.g. after new comparables arrived (WP 3B)."""
        from .agents.appraiser import appraise_many
        from .models import Lead

        valuations = appraise_many(Lead.query.filter(Lead.status != "dismissed").all())
        print(f"Valued {len(valuations)} leads, {sum(v.confidence > 0 for v in valuations)} with comparables.")

    @app.cli.command("init-db")
    def init_db():
        """Create the tables and the default settings."""
        db.create_all()
        for key, value in DEFAULT_SETTINGS.items():
            if db.session.get(Setting, key) is None:
                db.session.add(Setting(key=key, value=value))
        from .agents.market_watcher import seed_playbook

        seed_playbook()  # WP 3E: the hand-written starting playbook, only if there is none
        from .rules import seed_rulebook

        seed_rulebook()  # WP 5B: the minimal starting rulebook (SPEC decision 20), only if there are no rules
        db.session.commit()
        print("Database ready.")

    @app.cli.command("seed-demo")
    @click.option("--scan", is_flag=True, help="Also run the morning scan, to rehearse the scenes after 0:30.")
    @click.option("--yes", is_flag=True, help="Don't ask before wiping the database.")
    def seed_demo(scan, yes):
        """Reset everything to the start of the demo (WP 7B). Wipes every table; see data/demo.json."""
        from .demo import reset

        if not yes:
            click.confirm(f"This deletes everything in {app.config['SQLALCHEMY_DATABASE_URI']} and loads the demo "
                          "start. Go on?", abort=True)
        s = reset(scan=scan)
        print(f"Demo ready: {len(s['sellers'])} sellers, {s['rules']} rules, {s['criteria']} playbook criteria, "
              f"{s['prices']} prices, {s['news']} headlines; vector DB {s['vectors']}.")
        for name in s["sellers"]:
            print(f"  · {name}")
        if scan:
            print(f"Scanned: {s['leads']} leads, {s['linked']} linked to a demo seller.")
        else:
            print("Next: open the dashboard and click Scan now (scene 0:30).")

    return app
