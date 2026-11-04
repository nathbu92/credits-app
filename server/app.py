import os
import re
import json
import uuid
import sqlite3
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Flask, request, jsonify, make_response
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("ERROR_DB_PATH", BASE_DIR / "data" / "errors.sqlite3"))
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "PierideApp/Pieride").strip()
ALLOWED_ORIGINS = {
    item.strip().rstrip("/")
    for item in os.environ.get("ALLOWED_ORIGINS", "").split(",")
    if item.strip()
}
MAX_BODY_BYTES = 64 * 1024
RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "5"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES

# L'application écoute uniquement sur localhost : le proxy Funnel est le seul
# intermédiaire de confiance. ProxyFix lit la dernière valeur X-Forwarded-For.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0, x_port=0)

_rate = {}

def utc_now():
    return datetime.now(timezone.utc).isoformat()

def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS api_errors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                request_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                http_status INTEGER,
                message TEXT NOT NULL
            )
        """)
        db.commit()

def log_error(request_id, stage, message, http_status=None):
    # Important : ne jamais enregistrer le contenu du formulaire, l'adresse
    # e-mail, l'IP du visiteur ou le token GitHub.
    safe_message = str(message).replace(GITHUB_TOKEN, "[TOKEN]")[:1000]
    with sqlite3.connect(DB_PATH, timeout=5) as db:
        db.execute(
            """INSERT INTO api_errors
               (created_at, request_id, stage, http_status, message)
               VALUES (?, ?, ?, ?, ?)""",
            (utc_now(), request_id, stage, http_status, safe_message)
        )
        db.commit()
    app.logger.error("Bug-report failure id=%s stage=%s status=%s message=%s",
                     request_id, stage, http_status, safe_message)

def cors(response):
    origin = request.headers.get("Origin", "").rstrip("/")
    if origin in ALLOWED_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Max-Age"] = "600"
    response.headers["Cache-Control"] = "no-store"
    return response

@app.after_request
def add_cors(response):
    return cors(response)

@app.errorhandler(413)
def too_large(_error):
    return jsonify(error="Requête trop volumineuse."), 413

# Création du fichier/table au démarrage, y compris sous Gunicorn.
# Aucune ligne n'est insérée ici : SQLite reste vide tant qu'une erreur n'arrive.
init_db()

def rate_limited(client_ip):
    now = datetime.now(timezone.utc).timestamp()
    bucket = [stamp for stamp in _rate.get(client_ip, []) if now - stamp < 60]
    if len(bucket) >= RATE_LIMIT:
        _rate[client_ip] = bucket
        return True
    bucket.append(now)
    _rate[client_ip] = bucket
    return False

def clean_text(value, max_length, required=False):
    if not isinstance(value, str):
        value = ""
    value = value.strip()
    if required and not value:
        raise ValueError("Champ obligatoire manquant.")
    if len(value) > max_length:
        raise ValueError("Un champ dépasse la longueur autorisée.")
    return value

def build_issue_body(data):
    env = data.get("environment")
    if not isinstance(env, dict):
        env = {}

    browser = clean_text(env.get("browser"), 1000) or "Non renseigné"
    screen = clean_text(env.get("screen"), 100) or "Non renseigné"
    language = clean_text(env.get("language"), 80) or "Non renseigné"
    page = clean_text(env.get("page"), 2000) or "Non renseignée"

    # On évite d'accepter des URL autres que HTTP(S) dans le contexte.
    if page != "Non renseignée" and not re.match(r"^https?://", page, re.I):
        page = "URL non valide"

    return "\\n".join([
        "## Description",
        data["description"],
        "",
        "## Étapes pour reproduire",
        data["steps"] or "-",
        "",
        "## Comportement attendu",
        data["expected"] or "-",
        "",
        "## Environnement",
        f"- Navigateur : {browser}",
        f"- Écran : {screen}",
        f"- Langue : {language}",
        f"- Page : {page}",
        "",
        "## Contact",
        data["contact"] or "-",
        "",
        "_Envoyé depuis le formulaire de signalement._"
    ])

def create_github_issue(title, body):
    if not GITHUB_TOKEN:
        raise RuntimeError("Le token GitHub n'est pas configuré sur le serveur.")

    url = f"https://api.github.com/repos/{GITHUB_REPO}/issues"
    payload = json.dumps({"title": f"[Bug] {title}", "body": body}).encode("utf-8")
    req = Request(url, data=payload, method="POST", headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "bug-report-server"
    })
    try:
        with urlopen(req, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
            return result.get("html_url")
    except HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("message", f"GitHub HTTP {exc.code}")
        except Exception:
            detail = f"GitHub HTTP {exc.code}"
        raise RuntimeError(f"GitHub HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Connexion à GitHub impossible : {exc}") from exc

@app.route("/api/health", methods=["GET"])
def health():
    return jsonify(status="ok", service="bug-report-api")

@app.route("/api/bugs", methods=["OPTIONS"])
def bugs_options():
    return cors(make_response("", 204))

@app.route("/api/bugs", methods=["POST"])
def create_bug():
    request_id = str(uuid.uuid4())
    client_ip = request.remote_addr or "unknown"

    # Vérification Origin : les requêtes sans Origin (curl, outils) ne sont
    # pas bloquées par CORS ; la limitation de débit et la validation restent actives.
    origin = request.headers.get("Origin", "").rstrip("/")
    if origin and origin not in ALLOWED_ORIGINS:
        return jsonify(error="Origine non autorisée.", request_id=request_id), 403

    if rate_limited(client_ip):
        return jsonify(error="Trop de signalements depuis cette adresse. Réessaie dans une minute.",
                       request_id=request_id), 429

    if not request.is_json:
        return jsonify(error="Le contenu doit être au format JSON.", request_id=request_id), 400

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Corps JSON invalide.", request_id=request_id), 400

    # Honeypot : réponse neutre, sans créer d'issue ni enregistrer le contenu.
    if data.get("website"):
        return jsonify(message="Merci."), 200

    try:
        title = clean_text(data.get("title"), 120, required=True)
        description = clean_text(data.get("description"), 5000, required=True)
        steps = clean_text(data.get("steps"), 3000)
        expected = clean_text(data.get("expected"), 2000)
        contact = clean_text(data.get("contact"), 120)
        issue_data = {
            "description": description,
            "steps": steps,
            "expected": expected,
            "contact": contact,
            "environment": data.get("environment", {})
        }
        body = build_issue_body(issue_data)
    except ValueError as exc:
        return jsonify(error=str(exc), request_id=request_id), 400

    try:
        issue_url = create_github_issue(title, body)
        if not issue_url or not issue_url.startswith("https://github.com/"):
            raise RuntimeError("GitHub n'a pas retourné une URL d'issue valide.")
        # Aucune donnée n'est conservée en cas de succès.
        return jsonify(ok=True, html_url=issue_url), 201
    except Exception as exc:
        log_error(request_id, "github_create_issue", exc, 502)
        return jsonify(error="GitHub n'a pas pu créer l'issue. Le serveur a enregistré l'erreur.",
                       request_id=request_id), 502

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5200)
