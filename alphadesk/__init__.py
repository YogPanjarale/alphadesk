"""AlphaDesk: the deal desk of a mid-sized fund.  Run:  flask --app alphadesk run"""
from flask import Flask

from .config import DEFAULT_SETTINGS, Config
from .models import Setting, db


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config:
        app.config.update(config)
    db.init_app(app)

    from .fund import bp as fund_bp
    from .seller import bp as seller_bp

    app.register_blueprint(fund_bp)
    app.register_blueprint(seller_bp, url_prefix="/seller")

    from . import market_data  # WP 2E: its tables must be known before init-db / create_all

    market_data.register_cli(app)

    @app.cli.command("init-db")
    def init_db():
        """Create the tables and the default settings."""
        db.create_all()
        for key, value in DEFAULT_SETTINGS.items():
            if db.session.get(Setting, key) is None:
                db.session.add(Setting(key=key, value=value))
        db.session.commit()
        print("Database ready.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Reset everything to the start of the demo (WP 7B)."""
        raise SystemExit("Not built yet: WP 7B")

    return app
