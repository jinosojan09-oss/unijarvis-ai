"""UniJarvis WSGI entry point and authenticated portal API."""
import base64
import hmac
import json
import logging
import os
import re
import secrets
from http import HTTPStatus
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import quote

from portal.agents import AGENTS, WRITE_AGENTS, assist, confirm, infer
from portal.store import Database, change, digest, field, log, now, password_hash, password_matches, uid

STATIC = Path(__file__).with_name("static")
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
WEEK = 7 * 86400
MAX_FILE = 2 * 1024 * 1024
logger = logging.getLogger(__name__)


class Problem(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def json_response(data, status=200, headers=()):
    return status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", headers


def load_json(environ):
    if environ.get("CONTENT_TYPE", "").split(";")[0] != "application/json":
        raise Problem(415, "Send application/json.")
    size = int(environ.get("CONTENT_LENGTH") or "0")
    if not 0 < size <= 3_000_000:
        raise Problem(413, "Request body is missing or too large.")
    data = json.loads(environ["wsgi.input"].read(size))
    if not isinstance(data, dict):
        raise ValueError("Send a JSON object.")
    return data


def limit(query, subject, per_minute):
    timestamp = now()
    bucket = digest(f"{subject}:{timestamp // 60}")
    count = query("""INSERT INTO auth_limits VALUES (?, 1, ?)
        ON CONFLICT(bucket) DO UPDATE SET attempts = auth_limits.attempts + 1
        RETURNING attempts""", (bucket, timestamp)).fetchone()["attempts"]
    if count == 1:
        query("DELETE FROM auth_limits WHERE created < ?", (timestamp - 3600,))
    return count <= per_minute


class Portal:
    def __init__(self, settings=None, generate=infer):
        self.settings = os.environ if settings is None else settings
        self.generate = generate
        self.timezone = self.settings.get("CAMPUS_TIMEZONE", "UTC")
        self.secure = self.settings.get("APP_ENV") == "production"
        location = self.settings.get("DATABASE_URL") or "unijarvis.db"
        if self.secure and not location.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database.")
        if self.secure and any(len(self.settings.get(key, "")) < 16
                               for key in ("PROFESSOR_INVITE", "STUDENT_INVITE")):
            raise RuntimeError("Set distinct strong enrollment codes for both roles.")
        if self.settings.get("PROFESSOR_INVITE") and self.settings.get("PROFESSOR_INVITE") == self.settings.get("STUDENT_INVITE"):
            raise RuntimeError("Enrollment codes must differ.")
        self.db = Database(location)
        self.db.initialize()
        self.dummy_password = password_hash(secrets.token_hex(24))

    def cookie(self, value, age):
        secure = "; Secure" if self.secure else ""
        name = "__Host-uj" if self.secure else "uj"
        return ("Set-Cookie", f"{name}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}")

    def token(self, environ):
        cookies = SimpleCookie(environ.get("HTTP_COOKIE", ""))
        cookie = cookies.get("__Host-uj" if self.secure else "uj")
        return digest(cookie.value) if cookie else ""

    def __call__(self, environ, start_response):
        try:
            status, body, content_type, extra = self.route(environ)
        except Problem as error:
            status, body, content_type, extra = json_response({"error": str(error)}, error.status)
        except ValueError as error:
            status, body, content_type, extra = json_response(
                {"error": str(error) if not isinstance(error, (UnicodeError, json.JSONDecodeError))
                 else "Invalid request data."}, 400
            )
        except Exception as error:
            logger.error("Request failed: %s", type(error).__name__)
            status, body, content_type, extra = json_response({"error": "Service temporarily unavailable."}, 500)
        headers = [
            ("Content-Type", content_type), ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
            *extra,
        ]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [body]

    def route(self, env):
        method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
        if method == "GET" and path in ("/", "/app.js", "/style.css"):
            file = STATIC / ("index.html" if path == "/" else path[1:])
            content_type = {"/": "text/html", "/app.js": "text/javascript", "/style.css": "text/css"}[path]
            return 200, file.read_bytes(), content_type + "; charset=utf-8", ()
        if method == "GET" and path == "/healthz":
            with self.db.connect() as query:
                query("SELECT 1").fetchone()
            return json_response({"ok": True})
        if method == "POST" and path == "/telegram":
            expected = self.settings.get("TELEGRAM_WEBHOOK_SECRET", "")
            supplied = env.get("HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN", "")
            if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
                raise Problem(403, "Webhook authentication failed.")
            return self.telegram(load_json(env))
        if not path.startswith("/api/"):
            raise Problem(404, "Page not found.")
        if method == "POST":
            if env.get("HTTP_X_UNIJARVIS") != "1":
                raise Problem(403, "Request verification failed.")
            data = load_json(env)
        elif method != "GET":
            raise Problem(405, "Method not allowed.")
        if method == "POST" and path in ("/api/login", "/api/register"):
            ip = env.get("REMOTE_ADDR", "")
            if self.secure:
                ip = env.get("HTTP_X_FORWARDED_FOR", ip).split(",")[-1].strip()
            return self.authenticate(path, data, ip)

        token = self.token(env)
        with self.db.connect() as query:
            user = query("""SELECT users.* FROM users JOIN sessions ON users.id = sessions.user_id
                            WHERE sessions.token = ? AND sessions.expires > ?""", (token, now())).fetchone()
            if not user:
                raise Problem(401, "Sign in to continue.")
            if method == "GET" and path == "/api/dashboard":
                return self.dashboard(query, user)
            if method == "GET" and path.startswith("/api/file/"):
                return self.download(query, path.rsplit("/", 1)[-1])
            if method != "POST":
                raise Problem(404, "Page not found.")
            if path == "/api/logout":
                query("DELETE FROM sessions WHERE token = ?", (token,))
                log(query, user["id"], "logout", "", "web")
                return json_response({"ok": True}, headers=(self.cookie("", 0),))
            if path == "/api/link":
                code = secrets.token_urlsafe(16)
                query("UPDATE users SET link_code = ?, link_until = ? WHERE id = ?", (
                    digest(code), now() + 600, user["id"]
                ))
                return json_response({"code": code, "bot": self.settings.get("TELEGRAM_BOT_USERNAME", "")})
            if path == "/api/unlink":
                query("UPDATE users SET telegram = NULL, link_code = NULL, link_until = NULL WHERE id = ?", (user["id"],))
                log(query, user["id"], "unlink", "telegram", "web")
                return json_response({"ok": True})
            if path == "/api/post":
                if user["role"] != "professor":
                    raise Problem(403, "A professor account is required.")
                action = field(data, "action", 20)
                return json_response({"id": change(query, user, action, self.attachment(action, data), "web")})
            if path == "/api/assist":
                if not self.settings.get("GROQ_API_KEY"):
                    raise Problem(503, "AI is awaiting Groq configuration. Dashboard forms are available.")
                if not limit(query, "ai:" + user["id"], 6):
                    return json_response({"error": "Wait a minute before sending another prompt."}, 429)
                try:
                    answer, proposal = assist(query, user, data.get("agent", "auto"), data.get("message"), "web", self.generate, self.timezone)
                except ValueError as error:
                    log(query, user["id"], "agent_error", "request", "web")
                    return json_response({"error": str(error)}, 400)
                return json_response({"answer": answer, "proposal": proposal})
            if path == "/api/confirm":
                return json_response({"id": confirm(query, user, field(data, "proposal", 32), "web")})
        raise Problem(404, "Page not found.")

    def authenticate(self, path, data, ip):
        email = field(data, "email", 254).lower()
        password = data.get("password")
        if not EMAIL.fullmatch(email) or not isinstance(password, str) or not 1 <= len(password) <= 128:
            raise ValueError("Enter a valid email address and password.")
        with self.db.connect() as query:
            ip_allowed = limit(query, "auth:ip:" + ip, 30)
            email_allowed = limit(query, "auth:email:" + email, 8)
            if not ip_allowed or not email_allowed:
                return json_response({"error": "Too many attempts. Try again in a minute."}, 429)
            if path == "/api/register":
                role = data.get("role")
                if role not in ("professor", "student") or len(password) < 12:
                    return json_response({"error": "Choose a role and use a password of at least 12 characters."}, 400)
                expected = self.settings.get(role.upper() + "_INVITE", "")
                supplied = data.get("invite", "")
                if (role == "professor" and not expected) or (expected and (
                    not isinstance(supplied, str) or not hmac.compare_digest(expected.encode(), supplied.encode())
                )):
                    return json_response({"error": "Invalid enrollment code."}, 403)
                actor = uid()
                row = query("INSERT INTO users (id, email, password, role) VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(email) DO NOTHING RETURNING id",
                            (actor, email, password_hash(password), role)).fetchone()
                if not row:
                    return json_response({"error": "This email is already registered."}, 409)
                log(query, actor, "register", role, "web")
            else:
                row = query("SELECT id, password FROM users WHERE email = ?", (email,)).fetchone()
                if not password_matches(password, row["password"] if row else self.dummy_password) or not row:
                    return json_response({"error": "Invalid email or password."}, 401)
                actor = row["id"]
            token = secrets.token_urlsafe(32)
            query("DELETE FROM sessions WHERE expires <= ?", (now(),))
            query("INSERT INTO sessions VALUES (?, ?, ?)", (digest(token), actor, now() + WEEK))
            log(query, actor, "login", "", "web")
        return json_response({"ok": True}, headers=(self.cookie(token, WEEK),))

    def dashboard(self, query, user):
        posts = [dict(row) for row in query(
            "SELECT id, kind, title, body, due, filename, owner, created FROM posts ORDER BY created DESC, id LIMIT 200"
        )]
        for post in posts:
            post["editable"] = post.pop("owner") == user["id"]
        activity = [dict(row) for row in query(
            "SELECT action, subject, channel, created FROM audit WHERE actor = ? ORDER BY created DESC, id LIMIT 40",
            (user["id"],),
        )]
        return json_response({
            "email": user["email"], "role": user["role"], "linked": bool(user["telegram"]),
            "bot": self.settings.get("TELEGRAM_BOT_USERNAME", ""), "posts": posts, "activity": activity,
            "ai": bool(self.settings.get("GROQ_API_KEY")),
            "timezone": self.timezone,
            "agents": {key: value[0] for key, value in AGENTS.items()
                       if user["role"] == "professor" or key not in WRITE_AGENTS},
        })

    @staticmethod
    def attachment(action, data):
        if action != "homework" or not data.get("attachment"):
            return {key: value for key, value in data.items() if key not in ("attachment", "filename")}
        name = field(data, "filename", 150)
        if any(ord(char) < 32 or char in "/\\" for char in name):
            raise ValueError("Invalid attachment filename.")
        encoded = data["attachment"]
        if not isinstance(encoded, str):
            raise ValueError("Invalid attachment.")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("Invalid attachment.") from None
        if not 0 < len(raw) <= MAX_FILE:
            raise ValueError("Attachments must be 2 MB or smaller.")
        return data

    @staticmethod
    def download(query, post_id):
        row = query("SELECT filename, attachment FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row or not row["attachment"]:
            raise Problem(404, "Attachment not found.")
        return 200, base64.b64decode(row["attachment"]), "application/octet-stream", (
            ("Content-Disposition", "attachment; filename*=UTF-8''" + quote(row["filename"], safe="")),
        )

    def telegram(self, update):
        message = update.get("message")
        if not isinstance(message, dict) or type(update.get("update_id")) is not int:
            return json_response({"ok": True})
        chat, sender = message.get("chat", {}), message.get("from", {})
        prompt = message.get("text")
        if (not isinstance(prompt, str) or chat.get("type") != "private"
                or type(sender.get("id")) is not int or sender["id"] != chat.get("id")):
            return json_response({"ok": True})
        update_id, telegram_id = str(update["update_id"]), str(sender["id"])
        with self.db.connect() as query:
            claimed = query("INSERT INTO telegram_updates VALUES (?, '', ?) "
                            "ON CONFLICT(id) DO NOTHING RETURNING id", (update_id, now())).fetchone()
            if not claimed:
                return json_response({"ok": True})
            query("DELETE FROM telegram_updates WHERE created < ?", (now() - WEEK,))
            query("SAVEPOINT telegram_command")
            try:
                reply = self.telegram_command(query, telegram_id, prompt.strip())
            except ValueError as error:
                query("ROLLBACK TO SAVEPOINT telegram_command")
                reply = str(error)
            query("RELEASE SAVEPOINT telegram_command")
            query("UPDATE telegram_updates SET reply = ? WHERE id = ?", (reply[:4000], update_id))
        return json_response({"method": "sendMessage", "chat_id": chat["id"], "text": reply[:4000]})

    def telegram_command(self, query, telegram_id, prompt):
        command, _, value = prompt.partition(" ")
        command = command.split("@", 1)[0].lower()
        if command in ("/link", "/start") and value:
            if not limit(query, "telegram-link:" + telegram_id, 8):
                return "Wait a minute before trying another link code."
            # Serialize linking writes on PostgreSQL so two accounts cannot claim the same chat.
            if self.db.postgres:
                query("SELECT pg_advisory_xact_lock(?)", (int(telegram_id),))
            existing = query("SELECT id FROM users WHERE telegram = ?", (telegram_id,)).fetchone()
            if existing:
                return "This chat is already linked. Unlink it in the portal before switching accounts."
            row = query("""UPDATE users SET telegram = ?, link_code = NULL, link_until = NULL
                           WHERE link_code = ? AND link_until > ? AND telegram IS NULL RETURNING id""",
                        (telegram_id, digest(value.strip()), now())).fetchone()
            if not row:
                return "Invalid or expired link code. Generate a new one in the portal."
            log(query, row["id"], "link", "telegram", "telegram")
            return "Your account is linked. Send a question or a course request."
        user = query("SELECT id, role FROM users WHERE telegram = ?", (telegram_id,)).fetchone()
        if not user or command in ("/start", "/help"):
            return "Connect your account from the UniJarvis dashboard. Linked users can send a course question or request."
        if command == "/unlink":
            query("UPDATE users SET telegram = NULL, link_code = NULL, link_until = NULL WHERE id = ?", (user["id"],))
            log(query, user["id"], "unlink", "telegram", "telegram")
            return "Telegram disconnected."
        if command == "/confirm":
            confirm(query, user, value.strip(), "telegram")
            return "Published. The change is visible in the portal."
        if not self.settings.get("GROQ_API_KEY"):
            return "AI is awaiting Groq configuration."
        if not limit(query, "ai:" + user["id"], 6):
            return "Wait a minute before sending another prompt."
        answer, proposal = assist(query, user, "auto", prompt, "telegram", self.generate, self.timezone)
        if proposal:
            return answer[:3800] + "\n\nTo publish within 15 minutes, send /confirm " + proposal
        return answer


def create_app():
    return Portal()


if __name__ == "__main__":
    from wsgiref.simple_server import make_server

    port = int(os.getenv("PORT", "8000"))
    print(f"UniJarvis is running at http://localhost:{port}", flush=True)
    with make_server("127.0.0.1", port, create_app()) as server:
        server.serve_forever()

