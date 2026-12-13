"""Flask web UI + JSON API: search/browse, queue & worker status, configuration, logs."""
import collections
import hmac
import secrets
import shutil
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

from flask import (Flask, abort, flash, g, jsonify, make_response, redirect, render_template,
                   request, url_for)

from .. import __version__, registry
from ..core import config
from ..core.errors import RtvError
from ..core.queue import STATUS_ORDER, sort_rows, store as default_store
from ..sources import rtv365 as rtv  # noqa: F401  (registers the source)
from ..sources.rtv365 import SHOW_FILTERS, display_title, group_series, series_name
from ..worker import Worker

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
PAGE_SIZE = 30


class Cache:
    """Tiny TTL cache so browsing doesn't hammer the RTV API."""

    def __init__(self, ttl):
        self.ttl, self.data, self.lock = ttl, {}, threading.Lock()

    def get(self, key, fn):
        with self.lock:
            hit = self.data.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1]
        val = fn()
        with self.lock:
            self.data[key] = (time.time(), val)
        return val


def fmt_duration(sec):
    try:
        s = int(float(sec))
    except (TypeError, ValueError):
        return ""
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}h" if h else f"{m} min"


def fmt_eta(sec):
    if sec is None:
        return ""
    h, rest = divmod(int(sec), 3600)
    return f"{h}h {rest // 60:02d}m" if h else f"{rest // 60}m {rest % 60:02d}s"


def fmt_expiry(exp):
    try:
        d = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ""
    if d.year >= 2999:  # the API's "never expires" placeholder
        return "never"
    days = (d - datetime.now()).days
    return "expired" if d < datetime.now() else f"{d:%d.%m.%Y} ({days} d)"


def fmt_size(n):
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


# Browse sort options: key -> (label, default order, API sort field or None = sorted here)
SORTS = {"date": ("Added date", "desc", "date"),
         "expiry": ("Expiry date", "asc", "expirationDate"),
         "name": ("Name", "asc", "title"),
         "status": ("Status", "asc", None)}
EPISODE_SORT = ("episode", ("Episode order", "asc", None))
NEVER = "9999"  # sorts missing expiry dates last when ascending


def sort_recs(recs, sort, order, status):
    """Sort records here (used for status, which only exists in the local queue, and for series)."""
    rev = order == "desc"
    if sort == "episode":
        return recs[::-1] if rev else recs
    keys = {"status": lambda r: STATUS_ORDER.get(status.get(str(r["id"])), 5),
            "expiry": lambda r: r.get("expirationDate") or NEVER,
            "name": lambda r: display_title(r).strip().casefold(),
            "date": lambda r: r.get("broadcastDate") or ""}
    return sorted(recs, key=keys[sort], reverse=rev)  # stable: ties keep newest-first order


QUALITIES = [1080, 720, 576, 480, 360, 240]


def parse_quality(value):
    """Form value -> per-video options. '' = use the default (config: best available unless limited)."""
    if value == "audio":
        return {"audio": True}
    try:
        q = int(value)
    except (TypeError, ValueError):
        return {}
    return {"quality": q} if q in QUALITIES else {}


def quality_label(opts):
    if opts.get("audio"):
        return "audio (mp3)"
    return f"max {opts['quality']}p" if opts.get("quality") else "default"


def safe_next(url, default):
    p = urlparse(url or "")
    return url if url and url.startswith("/") and not url.startswith("//") and not p.netloc else default


def create_app(store=None, worker=None, source_name="rtv365"):
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.csrf = secrets.token_urlsafe(24)
    store = store or default_store
    worker = worker or Worker(store=store)
    app.worker = worker
    src = registry.SOURCES[source_name]
    libs_cache, series_cache, all_cache = Cache(3600), Cache(600), Cache(600)
    records = collections.OrderedDict()  # id -> (library, record) of recently shown results

    app.jinja_env.filters["qlabel"] = quality_label
    app.jinja_env.globals["rec_url"] = rtv.recording_url
    app.jinja_env.filters["snippet"] = lambda t, n=300: " ".join((t or "").split())[:n]
    app.jinja_env.globals["QUALITIES"] = QUALITIES

    def default_quality_label():
        q = config.get("quality")
        return "audio only" if config.get("audio_only") else (f"max {q}p" if q else "best available")
    app.jinja_env.globals["default_quality"] = default_quality_label

    for name, fn in (("dur", fmt_duration), ("eta", fmt_eta), ("exp", fmt_expiry), ("size", fmt_size)):
        app.jinja_env.filters[name] = fn

    # security -----------------------------------------------------------------
    def token():
        return config.get("web_token")

    @app.before_request
    def guard():
        if request.endpoint == "static":
            return
        host = request.host.split("]")[0] + "]" if request.host.startswith("[") else request.host.split(":")[0]
        if config.get("web_host") in ("127.0.0.1", "localhost", "::1") and host not in LOCAL_HOSTS:
            abort(400, "Unexpected Host header")  # DNS-rebinding protection for local-only mode
        if token() and request.endpoint != "login":
            sent = request.cookies.get("rtv_token") or \
                request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(sent.encode(), str(token()).encode()):
                if request.path.startswith("/api/"):
                    abort(401)
                return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if request.method in ("POST", "PUT", "DELETE"):
            sent = request.headers.get("X-CSRF") or request.form.get("csrf", "")
            if not hmac.compare_digest(sent.encode(), app.csrf.encode()):
                abort(403, "Bad CSRF token (reload the page)")

    @app.context_processor
    def inject():
        return dict(csrf=app.csrf, version=__version__, nav=request.endpoint)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if token() and hmac.compare_digest(request.form.get("token", "").encode(), str(token()).encode()):
                resp = make_response(redirect(safe_next(request.args.get("next"), url_for("queue_page"))))
                resp.set_cookie("rtv_token", str(token()), httponly=True, samesite="Strict")
                return resp
            flash("Wrong token.", "error")
        return render_template("login.html")

    # helpers ---------------------------------------------------------------------
    def libraries():
        return libs_cache.get("libs", src.libraries)

    def remember(lib, recs):
        for r in recs:
            records[str(r["id"])] = (lib, r)
        while len(records) > 5000:
            records.popitem(last=False)

    def status_by_id():
        return {r["id"]: r["status"] for r in store.read()}

    def counts(rows):
        c = collections.Counter(r["status"] for r in rows)
        return {k: c.get(k, 0) for k in ("downloading", "pending", "failed", "expired", "downloaded")}

    # browse ---------------------------------------------------------------------------
    @app.route("/")
    def index():
        return redirect(url_for("browse"))

    @app.route("/browse")
    def browse():
        ctx = dict(libs=[], lib=None, filters=[], recs=[], hits=0, page=1, pages=1, q="",
                   filt="", series=None, series_list=None, status=status_by_id(), error=None,
                   sorts={k: v[0] for k, v in SORTS.items()}, sort="date", order="", eff_order="desc")
        try:
            ctx["libs"] = libraries()
            lib = next((l for l in ctx["libs"] if str(l["id"]) == request.args.get("lib")), None)
            if lib:
                ctx.update(lib=lib, q=request.args.get("q", "").strip(), filt=request.args.get("filter", ""))
                ctx["page"] = max(1, request.args.get("page", 1, type=int))
                in_series = lib["title"] == "Serije" and request.args.get("series") is not None
                sorts = dict(SORTS)
                if in_series:
                    sorts = dict([EPISODE_SORT, *SORTS.items()])
                    ctx["sorts"] = {k: v[0] for k, v in sorts.items()}
                sort = request.args.get("sort")
                sort = sort if sort in sorts else next(iter(sorts))
                order = request.args.get("order") if request.args.get("order") in ("asc", "desc") else ""
                ctx.update(sort=sort, order=order, eff_order=order or sorts[sort][1])
                if lib["title"] == "Serije":
                    browse_series(lib, ctx)
                else:
                    ctx["filters"] = SHOW_FILTERS.get(lib["title"], [])
                    ids = ctx["filt"] if any(ctx["filt"] == i for _, i in ctx["filters"]) else None
                    query = ctx["q"] or None
                    api_sort = SORTS[sort][2]
                    if api_sort:
                        recs, hits = src.search(lib, ctx["page"], PAGE_SIZE, ids, query,
                                                sort=api_sort, order=ctx["eff_order"])
                    else:  # status: load the whole (cached) result set and sort here
                        allrecs = all_cache.get((lib["id"], ids, query),
                                                lambda: rtv.fetch_all(lib["id"], ids, query))
                        ordered = sort_recs(allrecs, sort, ctx["eff_order"], ctx["status"])
                        hits, start = len(ordered), (ctx["page"] - 1) * PAGE_SIZE
                        recs = ordered[start:start + PAGE_SIZE]
                    remember(lib, recs)
                    ctx.update(recs=recs, hits=hits, pages=max(1, -(-hits // PAGE_SIZE)))
        except RtvError as e:
            ctx["error"] = str(e)
        return render_template("browse.html", **ctx)

    def browse_series(lib, ctx):
        groups = series_cache.get(lib["id"], lambda: group_series(
            rtv.fetch_all(lib["id"])))
        name = request.args.get("series")
        if name is not None:
            eps = sort_recs(dict(groups).get(name, []), ctx["sort"], ctx["eff_order"], ctx["status"])
            remember(lib, eps)
            ctx.update(series=name, recs=eps, hits=len(eps))
        else:
            q = ctx["q"].lower()
            st = ctx["status"]
            # (name, episodes, newest broadcast, earliest expiry, most active queue status)
            items = [(n, len(e), max(x.get("broadcastDate") or "" for x in e)[:10],
                      min(x.get("expirationDate") or NEVER for x in e)[:10],
                      min(STATUS_ORDER.get(st.get(str(x["id"])), 5) for x in e))
                     for n, e in groups if q in n.lower()]
            idx = {"date": 2, "expiry": 3, "name": 0, "status": 4}[ctx["sort"]]
            ctx["series_list"] = sorted(items, key=(lambda i: i[0].casefold()) if idx == 0 else (lambda i: i[idx]),
                                        reverse=ctx["eff_order"] == "desc")

    @app.post("/queue/add")
    def queue_add():
        lib_id = request.form.get("lib")
        lib = next((l for l in libraries() if str(l["id"]) == lib_id), None)
        rows, missing = [], 0
        opts = parse_quality(request.form.get("quality"))
        for rid in request.form.getlist("id"):
            hit = records.get(rid)
            if lib and hit:
                row = src.to_row(lib, hit[1])
                row["options"] = {**row.get("options", {}), **opts}
                rows.append(row)
            else:
                missing += 1
        added = store.add(rows)
        msg = f"Added {added} video(s) to the queue."
        if missing:
            msg += f" {missing} could not be found (reload the list and try again)."
        flash(msg, "ok" if added else "error")
        return redirect(safe_next(request.form.get("next"), url_for("browse")))

    # queue -----------------------------------------------------------------------------
    def queue_ctx():
        rows = sort_rows(store.read())
        return dict(rows=rows, counts=counts(rows), w=worker.status(), external=not worker.running)

    @app.route("/queue")
    def queue_page():
        return render_template("queue.html", **queue_ctx())

    @app.route("/partials/queue")
    def queue_partial():
        return render_template("_queue.html", **queue_ctx())

    @app.post("/queue/<rec_id>/<action>")
    def queue_action(rec_id, action):
        if action == "retry":
            ok = bool(store.retry([rec_id]))
        elif action == "remove":
            ok = bool(store.remove([rec_id]))
        elif action == "top":
            ok = store.prioritize(rec_id)
        else:
            abort(404)
        return jsonify(ok=ok)

    @app.post("/queue/<rec_id>/quality")
    def queue_quality(rec_id):
        return jsonify(ok=store.set_options(rec_id, parse_quality(request.form.get("value"))))

    @app.post("/queue/retry-failed")
    def retry_failed():
        n = len(store.retry([r["id"] for r in store.read() if r["status"] in ("failed", "expired")]))
        return jsonify(ok=True, retried=n)

    @app.post("/worker/<action>")
    def worker_action(action):
        if action == "pause":
            worker.paused = True
        elif action == "resume":
            worker.paused = False
        elif action == "cancel":
            worker.cancel_current()
        elif action == "start":
            if not worker.start():
                return jsonify(ok=False, error="Another worker process holds worker.lock."), 409
        else:
            abort(404)
        return jsonify(ok=True)

    # logs ----------------------------------------------------------------------------------
    @app.route("/logs")
    def logs_page():
        return render_template("logs.html", lines=list(worker.logs))

    @app.route("/partials/logs")
    def logs_partial():
        return render_template("_logs.html", lines=list(worker.logs))

    # config ------------------------------------------------------------------------------------
    def config_ctx(errors=None, form=None):
        fields = config.all_fields()
        cur = config.load_config()
        groups = collections.OrderedDict()
        for f in fields:
            groups.setdefault(f.get("group", "Other"), []).append(f)
        dd = config.download_dir()
        probe = dd
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = None
        return dict(groups=groups, cur=cur, errors=errors or {}, form=form or {}, locked=config.env_locked,
                    eff_dir=dd, free=free, default=config.get)

    @app.route("/config", methods=["GET", "POST"])
    def config_page():
        if request.method == "GET":
            return render_template("config.html", **config_ctx())
        values = {}
        for f in config.all_fields():
            k = f["key"]
            if config.env_locked(f):
                continue
            if f["type"] == "bool":
                values[k] = k in request.form
            elif f["type"] == "secret":
                if request.form.get("clear_" + k):
                    values[k] = ""
                elif request.form.get(k):
                    values[k] = request.form[k]
            elif k in request.form:
                values[k] = request.form[k]
        clean, errors = config.validate(values)
        if errors:
            flash("Not saved: fix the errors below.", "error")
            return render_template("config.html", **config_ctx(errors, request.form)), 400
        old = {f["key"]: config.get(f["key"]) for f in config.all_fields()}
        config.save(clean)
        changed = [f["label"] for f in config.all_fields()
                   if f.get("restart") and config.get(f["key"]) != old[f["key"]]]
        flash("Saved." + (f" Restart the web app for: {', '.join(changed)}." if changed else ""), "ok")
        return redirect(url_for("config_page"))

    # JSON API -----------------------------------------------------------------------------------
    @app.route("/api/status")
    def api_status():
        rows = store.read()
        return jsonify(worker=worker.status(), counts=counts(rows))

    @app.route("/api/queue")
    def api_queue():
        return jsonify(sort_rows(store.read()))

    @app.route("/api/libraries")
    def api_libraries():
        try:
            return jsonify(libraries())
        except RtvError as e:
            return jsonify(error=str(e)), 502

    @app.route("/api/search")
    def api_search():
        try:
            lib = next((l for l in libraries() if str(l["id"]) == request.args.get("lib")), None)
            if not lib:
                return jsonify(error="unknown library"), 404
            recs, hits = src.search(lib, request.args.get("page", 1, type=int), PAGE_SIZE,
                                    request.args.get("filter") or None, request.args.get("q") or None)
        except RtvError as e:
            return jsonify(error=str(e)), 502
        remember(lib, recs)
        return jsonify(hits=hits, recordings=recs)

    @app.route("/api/config")
    def api_config():
        cfg = config.load_config()
        return jsonify({k: ("***" if k == "web_token" and v else v) for k, v in cfg.items()})

    @app.errorhandler(400)
    @app.errorhandler(403)
    def err(e):
        return render_template("error.html", e=e), e.code

    return app
