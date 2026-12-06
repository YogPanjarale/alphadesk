"""Offline backup demo (WP 8C): the whole SPEC §10 demo with no LLM key and no internet.

    flask --app alphadesk demo-offline --reset      reset to the demo start (like seed-demo --yes) and serve
    flask --app alphadesk demo-offline              serve the current database offline
        --port 5000   --scan (with --reset: also run the morning scan)   --allow-network (don't block sockets)

What "offline" means here:
  - OFFLINE_CONFIG: mock mode, no LLM / Alpha Vantage / eBay keys (even if .env has them), hashed embeddings
    (vectors.py never downloads the MiniLM model in mock mode, R38). Prices and news come from
    data/snapshots/markets.json, listings from data/snapshots/*.json, seller replies from the personas'
    fixed answers.
  - block_network(): every outbound socket to a non-loopback address raises OfflineError, so anything that
    still tries the internet fails loudly in the terminal instead of hanging the demo. Loopback (the browser
    talking to this server) is allowed.
  - Pages load Tailwind, HTMX and Cytoscape from alphadesk/static/vendor/ (R1, R24).
The server binds to 127.0.0.1 only, one process, no reloader (R40, R59). The scheduler runs as usual.
"""
import ipaddress
import logging
import os
import socket
import threading

import click

OFFLINE_CONFIG = {
    "MOCK": True,
    "LLM_API_KEY": "",
    "ALPHAVANTAGE_API_KEY": "",
    "EBAY_CLIENT_ID": "",
    "EBAY_CLIENT_SECRET": "",
    "EMBEDDINGS": "hash",
}
OFFLINE_ENV = {"ALPHADESK_MOCK": "1", "ALPHADESK_EMBEDDINGS": "hash", "LLM_API_KEY": "", "ALPHAVANTAGE_API_KEY": "",
               "EBAY_CLIENT_ID": "", "EBAY_CLIENT_SECRET": ""}
LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", ""}

blocked: list[str] = []  # every address something tried to reach while blocked (for the CLI and tests)
_saved: dict = {}
_lock = threading.Lock()
_log = logging.getLogger(__name__)


class OfflineError(OSError):
    """Something tried to reach the internet while the offline demo blocks it."""


def is_loopback(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).strip("[]").lower()
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False  # a host name: resolving it would already use the network


def _check(address, what: str) -> None:
    host = address[0] if isinstance(address, tuple) else None  # AF_UNIX paths etc. are local
    if isinstance(address, tuple) and not is_loopback(host):
        blocked.append(f"{what} {address[0]}:{address[1] if len(address) > 1 else ''}")
        _log.warning("Offline demo: blocked %s to %s", what, address[0])
        raise OfflineError(f"AlphaDesk offline demo: network blocked ({what} {address[0]})")


def block_network() -> None:
    """Make every non-loopback connect / DNS lookup in this process raise OfflineError. Idempotent."""
    with _lock:
        if _saved:
            return
        _saved.update(connect=socket.socket.connect, connect_ex=socket.socket.connect_ex,
                      getaddrinfo=socket.getaddrinfo, sendto=socket.socket.sendto)

        def connect(self, address):
            _check(address, "connect")
            return _saved["connect"](self, address)

        def connect_ex(self, address):
            _check(address, "connect")
            return _saved["connect_ex"](self, address)

        def sendto(self, data, *args):
            _check(args[-1] if args else None, "sendto")
            return _saved["sendto"](self, data, *args)

        def getaddrinfo(host, *args, **kwargs):
            if not is_loopback(host):
                blocked.append(f"dns {host}")
                _log.warning("Offline demo: blocked a DNS lookup of %s", host)
                raise OfflineError(f"AlphaDesk offline demo: network blocked (DNS lookup of {host})")
            return _saved["getaddrinfo"](host, *args, **kwargs)

        socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto = connect, connect_ex, sendto
        socket.getaddrinfo = getaddrinfo


def unblock_network() -> None:
    with _lock:
        if not _saved:
            return
        socket.socket.connect, socket.socket.connect_ex = _saved["connect"], _saved["connect_ex"]
        socket.socket.sendto, socket.getaddrinfo = _saved["sendto"], _saved["getaddrinfo"]
        _saved.clear()


def network_blocked() -> bool:
    return bool(_saved)


def make_offline(app) -> None:
    """Force mock mode and offline settings on an app that's already created (overrides .env)."""
    os.environ.update(OFFLINE_ENV)
    app.config.update(OFFLINE_CONFIG)
    with app.app_context():
        from . import vectors

        vectors.reset_store()  # built again with hashed embeddings on first use


def register_cli(app) -> None:
    @app.cli.command("demo-offline")
    @click.option("--reset", is_flag=True, help="Reset to the demo start first (wipes the database, like seed-demo).")
    @click.option("--scan", is_flag=True, help="With --reset: also run the morning scan (rehearse after 0:30).")
    @click.option("--port", default=5000, show_default=True, help="Port on 127.0.0.1.")
    @click.option("--allow-network", is_flag=True, help="Don't block outbound sockets (mock mode still on).")
    def demo_offline(reset, scan, port, allow_network):
        """The offline backup demo (WP 8C): mock mode, snapshots, no LLM key, internet blocked, one server."""
        from werkzeug.serving import run_simple

        make_offline(app)
        if not allow_network:
            block_network()
        if reset:
            from .demo import reset as demo_reset

            s = demo_reset(scan=scan)
            print(f"Demo reset: {len(s['sellers'])} sellers, {s['rules']} rules, {s['prices']} prices, "
                  f"{s['news']} headlines" + (f", {s['leads']} leads" if scan else "") + ".", flush=True)
        print(f"AlphaDesk OFFLINE backup demo | mock mode | "
              f"{'internet blocked' if network_blocked() else 'internet NOT blocked'} | "
              f"fund at http://127.0.0.1:{port}/ | Seller Sim at http://127.0.0.1:{port}/seller/ | Ctrl+C stops", flush=True)
        try:
            run_simple("127.0.0.1", port, app, threaded=True, use_reloader=False, use_debugger=False)
        finally:
            if blocked:
                print(f"Blocked {len(blocked)} network attempt(s): {', '.join(sorted(set(blocked))[:10])}")
