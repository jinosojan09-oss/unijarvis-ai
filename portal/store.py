"""Database and authentication primitives shared by the web and bot."""
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import date

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('professor', 'student')),
        telegram TEXT UNIQUE, link_code TEXT UNIQUE, link_until BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS posts (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id),
        kind TEXT NOT NULL CHECK (kind IN ('homework', 'announcement')), title TEXT NOT NULL,
        body TEXT NOT NULL, due TEXT, filename TEXT, attachment TEXT, created BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES users(id),
        action TEXT NOT NULL, subject TEXT NOT NULL, channel TEXT NOT NULL, created BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS proposals (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES users(id),
        payload TEXT NOT NULL, expires BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS telegram_updates (
        id TEXT PRIMARY KEY, reply TEXT NOT NULL, created BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS auth_limits (
        bucket TEXT PRIMARY KEY, attempts INTEGER NOT NULL, created BIGINT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS audit_actor_created ON audit(actor, created)",
    "CREATE INDEX IF NOT EXISTS posts_kind_created ON posts(kind, created)",
)


def now():
    return int(time.time())


def uid():
    return uuid.uuid4().hex


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password):
    salt = secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return salt + ":" + value.hex()


def password_matches(password, stored):
    salt, expected = stored.split(":")
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return hmac.compare_digest(value.hex(), expected)


class Database:
    def __init__(self, location):
        self.location = location
        self.postgres = location.startswith(("postgres://", "postgresql://"))

    @contextmanager
    def connect(self):
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row

            connection = psycopg.connect(self.location, row_factory=dict_row, connect_timeout=7)
        else:
            connection = sqlite3.connect(self.location, timeout=10)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield lambda sql, values=(): connection.execute(
                sql.replace("?", "%s") if self.postgres else sql, values
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as query:
            if self.postgres:
                query("SELECT pg_advisory_xact_lock(52739682)")
            for statement in SCHEMA:
                query(statement)


def log(query, actor, action, subject, channel):
    query("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?)", (uid(), actor, action, subject, channel, now()))


def change(query, user, action, data, channel):
    if user["role"] != "professor":
        raise ValueError("A professor account is required.")
    if action in ("homework", "announcement"):
        title = field(data, "title", 120)
        body = field(data, "body", 5000)
        due = deadline(data) if action == "homework" else None
        post_id = uid()
        query("INSERT INTO posts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            post_id, user["id"], action, title, body, due,
            data.get("filename"), data.get("attachment"), now()
        ))
    elif action in ("deadline", "edit", "delete"):
        post_id = field(data, "id", 32)
        post = query("SELECT owner, kind FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post or post["owner"] != user["id"]:
            raise ValueError("Select one of your own posts.")
        if action == "deadline" and post["kind"] != "homework":
            raise ValueError("Only homework has a deadline.")
        if action == "deadline":
            query("UPDATE posts SET due = ? WHERE id = ?", (deadline(data), post_id))
        elif action == "edit":
            due = deadline(data) if post["kind"] == "homework" else None
            query("UPDATE posts SET title = ?, body = ?, due = ? WHERE id = ?", (
                field(data, "title", 120), field(data, "body", 5000), due, post_id
            ))
        else:
            query("DELETE FROM posts WHERE id = ?", (post_id,))
    else:
        raise ValueError("Unknown portal action.")
    log(query, user["id"], action, post_id, channel)
    return post_id


def field(data, name, limit):
    value = data.get(name)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ValueError(f"{name.capitalize()} must contain 1–{limit} characters.")
    return value.strip()


def deadline(data):
    value = field(data, "due", 10)
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("Enter a deadline in YYYY-MM-DD format.")

