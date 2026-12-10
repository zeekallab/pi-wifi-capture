#!/usr/bin/env python3
"""Web UI for the Pi Wi-Fi capture radios (wifi-radio@<id> units)."""
import datetime
import json
import os
import threading
import time

from flask import (Flask, Response, jsonify, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import health
import radios

CONF_DIR = radios.CONF_DIR
AUTH_FILE = os.path.join(CONF_DIR, "ui-auth.json")
SECRET_FILE = os.path.join(CONF_DIR, "ui-secret")
CERT = os.path.join(CONF_DIR, "ui-cert.pem")
KEY = os.path.join(CONF_DIR, "ui-key.pem")
PORT = int(os.environ.get("WIFI_GRE_UI_PORT", "443"))
HTTP_PORT = int(os.environ.get("WIFI_GRE_UI_HTTP_PORT", "80"))  # 0 disables the redirect

app = Flask(__name__)
with open(SECRET_FILE) as f:
    app.secret_key = f.read().strip()
app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Strict",
                  PERMANENT_SESSION_LIFETIME=datetime.timedelta(hours=8),
                  MAX_CONTENT_LENGTH=256 * 1024)

lock = threading.Lock()          # serialises config changes
failures = {}                    # ip -> (count, locked_until)


def auth():
    with open(AUTH_FILE) as f:
        return json.load(f)


@app.before_request
def guard():
    if request.endpoint in ("login", "static"):
        return None
    if not session.get("user"):
        if request.path.startswith("/api/"):
            return jsonify(error="login required"), 401
        return redirect(url_for("login"))
    # CSRF: state-changing API calls must come from our own page's fetch().
    if request.method != "GET" and request.headers.get("X-WifiGre") != "1":
        return jsonify(error="missing request header"), 403
    return None


@app.after_request
def headers(resp):
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; "
                                               "style-src 'self'; script-src 'self'; "
                                               "frame-ancestors 'none'")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "?"
        count, until = failures.get(ip, (0, 0))
        if until > time.time():
            error = f"Too many attempts; try again in {int(until - time.time())} s"
        else:
            a = auth()
            if (request.form.get("username") == a["username"]
                    and check_password_hash(a["hash"], request.form.get("password", ""))):
                failures.pop(ip, None)
                session.clear()
                session["user"] = a["username"]
                session.permanent = True
                return redirect(url_for("index"))
            count += 1
            failures[ip] = (count, time.time() + 30 if count >= 5 else 0)
            error = "Wrong username or password"
            time.sleep(1)
    return render_template("login.html", error=error)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template("index.html", user=session["user"])


# ---------------------------------------------------------------- API
def _state():
    conf = radios.load()
    adapters = radios.discover()
    out = []
    for rid in sorted(set(adapters) | set(conf["radios"])):
        a = adapters.get(rid)
        r = conf["radios"].get(rid) or radios.default_radio(a)
        st = radios.stats(rid)
        if st and time.time() - st.get("ts", 0) > 10:
            st["stale"] = True
        out.append({"id": rid, "present": a is not None, "adapter": a, "config": r,
                    "configured": rid in conf["radios"], "unit": radios.unit_state(rid),
                    "stats": st})
    return conf, adapters, out


@app.get("/api/state")
def api_state():
    conf, adapters, out = _state()
    return jsonify(country=conf["country"], reg_country=radios.reg_country(), gre=conf["gre"],
                   presets={k: v for k, v in radios.PRESETS.items()},
                   countries=radios.COUNTRIES, radios=out)


@app.get("/api/health")
def api_health():
    usb = sum(1 for a in radios.discover().values() if a["bus"] == "usb")
    return jsonify(health.snapshot(usb))


@app.post("/api/radio/<rid>")
def api_radio(rid):
    if not radios.ID_RE.match(rid):
        return jsonify(error="bad radio id"), 400
    with lock:
        conf = radios.load()
        adapters = radios.discover()
        a = adapters.get(rid)
        if a is None:
            return jsonify(error="adapter is not plugged in"), 409
        if not a["caps"]["monitor"]:
            return jsonify(error="this adapter does not support monitor mode"), 409
        try:
            r = radios.validate_radio(request.get_json(force=True), a)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        conf["radios"][rid] = r
        radios.save(conf)
        try:
            radios.apply_radio(rid, a, r, conf)
        except (RuntimeError, ValueError) as e:
            return jsonify(error=f"saved, but applying failed: {e}"), 500
    return jsonify(ok=True, config=r)


@app.post("/api/radio/<rid>/<action>")
def api_radio_action(rid, action):
    if not radios.ID_RE.match(rid) or action not in ("start", "stop", "restart"):
        return jsonify(error="bad request"), 400
    with lock:
        conf = radios.load()
        a = radios.discover().get(rid)
        r = conf["radios"].get(rid)
        if a is None or r is None:
            return jsonify(error="adapter not plugged in or not configured yet (press Apply)"), 409
        try:
            if action == "stop":
                r["enabled"] = False
            else:
                r["enabled"] = True
            radios.save(conf)
            radios.apply_radio(rid, a, r, conf)
        except (RuntimeError, ValueError) as e:
            return jsonify(error=str(e)), 500
    return jsonify(ok=True)


@app.get("/api/radio/<rid>/logs")
def api_logs(rid):
    if not radios.ID_RE.match(rid):
        return jsonify(error="bad radio id"), 400
    return jsonify(logs=radios.logs(rid))


def _apply_all(conf, adapters):
    errors = []
    for rid, r in conf["radios"].items():
        a = adapters.get(rid)
        if a is None:
            continue
        try:
            radios.apply_radio(rid, a, r, conf)
        except (RuntimeError, ValueError) as e:
            errors.append(f"{r['name'] or rid}: {e}")
    return errors


@app.post("/api/global")
def api_global():
    body = request.get_json(force=True) or {}
    with lock:
        conf = radios.load()
        adapters = radios.discover()
        try:
            conf["country"] = radios.validate_country(body.get("country", conf["country"]))
            conf["gre"]["dest"] = radios.validate_dest(body.get("gre_dest", conf["gre"]["dest"]))
            conf["gre"]["transport"] = radios.validate_transport(body.get("transport", conf["gre"]["transport"]))
            conf = radios.validate_config(conf, adapters)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        radios.save(conf)
        errors = _apply_all(conf, adapters)
    return jsonify(ok=not errors, errors=errors)


@app.post("/api/restart-all")
def api_restart_all():
    with lock:
        conf = radios.load()
        errors = _apply_all(conf, radios.discover())
    return jsonify(ok=not errors, errors=errors)


@app.get("/api/export")
def api_export():
    body = json.dumps(radios.load(), indent=2, sort_keys=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Response(body, mimetype="application/json", headers={
        "Content-Disposition": f'attachment; filename="wifi-gre-config-{stamp}.json"'})


@app.post("/api/import")
def api_import():
    with lock:
        adapters = radios.discover()
        try:
            conf = radios.validate_config(request.get_json(force=True), adapters)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        old = radios.load()
        radios.save(conf)
        for rid in old["radios"]:
            if rid not in conf["radios"] and rid in adapters:
                try:
                    radios.ctl("disable", rid)
                except RuntimeError:
                    pass
        errors = _apply_all(conf, adapters)
    return jsonify(ok=not errors, errors=errors)


@app.post("/api/password")
def api_password():
    body = request.get_json(force=True) or {}
    a = auth()
    if not check_password_hash(a["hash"], body.get("current", "")):
        return jsonify(error="current password is wrong"), 403
    new = body.get("new", "")
    if len(new) < 8:
        return jsonify(error="new password must be at least 8 characters"), 400
    a["hash"] = generate_password_hash(new)
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(a, f)
    os.replace(tmp, AUTH_FILE)
    return jsonify(ok=True)


def http_redirect(host):
    """Plain-http listener that only redirects to the https UI."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            target = (self.headers.get("Host") or "").split(":")[0] or "localhost"
            port = "" if PORT == 443 else f":{PORT}"
            self.send_response(301)
            self.send_header("Location", f"https://{target}{port}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        do_HEAD = do_POST = do_GET

        def log_message(self, *args):
            pass

    ThreadingHTTPServer((host, HTTP_PORT), Redirect).serve_forever()


if __name__ == "__main__":
    host = os.environ.get("WIFI_GRE_UI_HOST", "0.0.0.0")
    if HTTP_PORT:
        threading.Thread(target=http_redirect, args=(host,), daemon=True).start()
    app.run(host=host, port=PORT,
            ssl_context=(CERT, KEY), threaded=True)
