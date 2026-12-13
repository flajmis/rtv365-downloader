#!/usr/bin/env python3
"""Web interface: browse/search RTV 365, manage the queue, watch download status, edit config.

  python3 rtv_web.py [--host 127.0.0.1] [--port 8765] [--no-worker]

Defaults come from config.json (web_host, web_port). Binding to anything other than
localhost requires an access token (web_token).
"""
import argparse
import logging
import sys

from rtv365 import downloaders  # noqa: F401  (registers downloaders)
from rtv365.core import config
from rtv365.core.paths import WEB_LOG
from rtv365.web.app import create_app

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main():
    ap = argparse.ArgumentParser(description="RTV 365 web interface")
    ap.add_argument("--host", help="listen address (default: config web_host / 127.0.0.1)")
    ap.add_argument("--port", type=int, help="port (default: config web_port / 8765)")
    ap.add_argument("--no-worker", action="store_true", help="do not start the download worker")
    a = ap.parse_args()

    host = a.host or config.get("web_host")
    port = a.port or int(config.get("web_port"))
    if host not in LOOPBACK and not config.get("web_token"):
        sys.exit(f"Refusing to listen on {host} without an access token. "
                 "Set web_token in config.json (or the Config page) first.")

    logging.basicConfig(filename=WEB_LOG, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    app = create_app()
    if config.get("autostart_worker") and not a.no_worker:
        if app.worker.start():
            print("Download worker started.")
        else:
            print("Another worker holds worker.lock; not starting one here.")
    print(f"Web interface: http://{host}:{port}/")
    from werkzeug.serving import make_server
    srv = make_server(host, port, app, threaded=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping (a running download is put back to pending)...")
    finally:
        app.worker.stop()


if __name__ == "__main__":
    main()
