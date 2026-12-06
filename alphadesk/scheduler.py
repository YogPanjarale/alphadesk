"""Background jobs (WP 3A): the morning scan at the time in Settings ("scan_schedule", default "daily 07:00"),
and the market watch at the same time (WP 3E: fetch prices and news, apply the playbook).
The daily market review (WP 6C) can add its job here with `add_job`.
The Risk agent (WP 5C) reviews the rulebook daily at RISK_TIME, before the morning scan.

The scheduler starts on the web server's first request, so tests, `flask init-db` and other CLI commands
never start it. Turn it off with ALPHADESK_SCHEDULER=0 in .env. It is never started when TESTING is on.
The demo clock (SPEC §2, 30 s per simulated day) is not applied here: the scan runs on real time.
The simulator (WP 4E) checks open positions every SIM_JOB_SECONDS; it applies the demo clock itself.
"""
import os
import re
import threading

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

DEFAULT_TIME = (7, 0)
SCAN_JOB_ID = "morning_scan"
MARKET_JOB_ID = "market_watch"
SIM_JOB_ID = "simulator_update"
SIM_JOB_SECONDS = 10  # a third of a simulated day on the 30 s demo clock
RISK_JOB_ID = "risk_review"
RISK_TIME = (6, 30)  # daily, before the default 07:00 scan, so the day starts with an up-to-date rulebook

_lock = threading.Lock()
_scheduler: BackgroundScheduler | None = None


def parse_schedule(text: str | None) -> tuple[int, int]:
    """'daily 07:00' (or just '07:00') -> (7, 0). Anything else -> 07:00."""
    match = re.fullmatch(r"\s*(?:daily\s+)?(\d{1,2}):(\d{2})\s*", text or "")
    if not match:
        return DEFAULT_TIME
    hour, minute = int(match.group(1)), int(match.group(2))
    return (hour, minute) if hour < 24 and minute < 60 else DEFAULT_TIME


def scan_job(app) -> int:
    """The morning scan (Scout + Appraiser), run inside an app context. Returns the number of new leads."""
    from .pipeline import morning_scan

    with app.app_context():
        return len(morning_scan())


def market_job(app) -> int:
    """The market watch (WP 3E), run inside an app context. Returns the number of new suggestions."""
    from .pipeline import market_watch

    with app.app_context():
        return len(market_watch())


def sim_job(app) -> None:
    """The simulator (WP 4E): close open positions that hit target, stop or expiry; refresh the rest."""
    from .simulator import update_open_positions

    with app.app_context():
        update_open_positions()


def risk_job(app) -> int:
    """The daily Risk agent review (WP 5C). Returns the number of rules it created or proposed."""
    from .agents.risk_agent import review

    with app.app_context():
        return len(review())


def _schedule_text(app) -> str | None:
    from .models import Setting, db

    with app.app_context():
        try:
            row = db.session.get(Setting, "scan_schedule")
        except Exception:  # tables not created yet (before init-db)
            return None
        return row.value if row else None


def start(app) -> BackgroundScheduler | None:
    """Start the scheduler once per process. Returns None when it is switched off."""
    global _scheduler
    if app.testing or not app.config.get("SCHEDULER_ENABLED", True):
        return None
    with _lock:
        if _scheduler is not None:
            return _scheduler
        hour, minute = parse_schedule(_schedule_text(app))
        scheduler = BackgroundScheduler(daemon=True)
        scheduler.add_job(scan_job, CronTrigger(hour=hour, minute=minute), args=[app], id=SCAN_JOB_ID,
                          replace_existing=True, coalesce=True, misfire_grace_time=3600)
        scheduler.add_job(market_job, CronTrigger(hour=hour, minute=minute), args=[app], id=MARKET_JOB_ID,
                          replace_existing=True, coalesce=True, misfire_grace_time=3600)
        scheduler.add_job(sim_job, IntervalTrigger(seconds=SIM_JOB_SECONDS), args=[app], id=SIM_JOB_ID,
                          replace_existing=True, coalesce=True, max_instances=1)
        scheduler.add_job(risk_job, CronTrigger(hour=RISK_TIME[0], minute=RISK_TIME[1]), args=[app],
                          id=RISK_JOB_ID, replace_existing=True, coalesce=True, misfire_grace_time=3600)
        scheduler.start()
        _scheduler = scheduler
        app.logger.info("Scheduler started: morning scan daily at %02d:%02d", hour, minute)
        return scheduler


def reschedule_scan(schedule_text: str) -> bool:
    """Call after the scan time changes in Settings (WP 4A). False if the scheduler isn't running."""
    if _scheduler is None:
        return False
    hour, minute = parse_schedule(schedule_text)
    for job_id in (SCAN_JOB_ID, MARKET_JOB_ID):
        _scheduler.reschedule_job(job_id, trigger=CronTrigger(hour=hour, minute=minute))
    return True


def init_app(app) -> None:
    app.config.setdefault("SCHEDULER_ENABLED", os.getenv("ALPHADESK_SCHEDULER", "1") == "1")

    @app.before_request
    def _start_scheduler_once():
        if _scheduler is None:
            start(app)
