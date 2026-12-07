"""SQLite waits for the write lock instead of raising "database is locked" (WAL + busy_timeout)."""
import threading

from sqlalchemy import text

from alphadesk import create_app
from alphadesk.models import db


def test_file_database_uses_wal_and_busy_timeout(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 't.db'}"})
    with app.app_context():
        assert db.session.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
        assert db.session.execute(text("PRAGMA busy_timeout")).scalar() == 30000


def test_second_writer_waits_for_the_first(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 't.db'}"})
    with app.app_context():
        db.session.execute(text("CREATE TABLE t (x INTEGER)"))
        db.session.commit()
    holding, errors = threading.Event(), []

    def first():
        with app.app_context():
            db.session.execute(text("INSERT INTO t VALUES (1)"))  # takes the write lock
            holding.set()
            threading.Event().wait(1.0)  # hold it for a second
            db.session.commit()

    def second():
        holding.wait()
        try:
            with app.app_context():
                db.session.execute(text("INSERT INTO t VALUES (2)"))
                db.session.commit()
        except Exception as e:  # "database is locked" before the fix
            errors.append(e)

    a, b = threading.Thread(target=first), threading.Thread(target=second)
    a.start(); b.start(); a.join(); b.join()
    assert not errors
    with app.app_context():
        assert db.session.execute(text("SELECT COUNT(*) FROM t")).scalar() == 2
