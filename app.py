#!/usr/bin/env python3
import hashlib
import hmac
import html
import os
import re
import secrets
import json
import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import SimpleConnectionPool
import redis
from datetime import datetime, timezone
from functools import wraps
from socketserver import ThreadingMixIn
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from markupsafe import Markup
from werkzeug.middleware.proxy_fix import ProxyFix

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://monadic:monadic@postgres:5432/monadic?sslmode=disable")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
SITE_NAME = os.environ.get("APP_TITLE", "Monadic")
MAX_POST_LENGTH = 280
MAX_BIO_LENGTH = 200
MAX_DM_LENGTH = 1000
PASSWORD_ITERATIONS = 260000

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
MENTION_RE = re.compile(r"(?<!\w)@([A-Za-z0-9_]{3,20})")
HASHTAG_RE = re.compile(r"(?<!\w)#([A-Za-z0-9_]{1,64})")
TOKEN_RE = re.compile(r"(https?://[^\s<]+|(?<!\w)@[A-Za-z0-9_]{3,20}|(?<!\w)#[A-Za-z0-9_]{1,64})")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id BIGSERIAL PRIMARY KEY, username TEXT NOT NULL UNIQUE, username_lower TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', avatar_url TEXT NOT NULL DEFAULT '', banner_url TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS posts (id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', reply_to_id BIGINT REFERENCES posts(id) ON DELETE SET NULL, quote_post_id BIGINT REFERENCES posts(id) ON DELETE SET NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS follows (follower_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, followee_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (follower_id, followee_id));
CREATE TABLE IF NOT EXISTS likes (user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, post_id BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (user_id, post_id));
CREATE TABLE IF NOT EXISTS bookmarks (user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, post_id BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (user_id, post_id));
CREATE TABLE IF NOT EXISTS reposts (user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, post_id BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (user_id, post_id));
CREATE TABLE IF NOT EXISTS notifications (id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, actor_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, post_id BIGINT REFERENCES posts(id) ON DELETE CASCADE, kind TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), read_at TIMESTAMPTZ NULL);
CREATE TABLE IF NOT EXISTS post_tags (post_id BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE, tag TEXT NOT NULL, PRIMARY KEY (post_id, tag));
CREATE TABLE IF NOT EXISTS direct_threads (id BIGSERIAL PRIMARY KEY, user_a_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, user_b_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE (user_a_id, user_b_id));
CREATE TABLE IF NOT EXISTS direct_messages (id BIGSERIAL PRIMARY KEY, thread_id BIGINT NOT NULL REFERENCES direct_threads(id) ON DELETE CASCADE, sender_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS direct_reads (thread_id BIGINT NOT NULL REFERENCES direct_threads(id) ON DELETE CASCADE, user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, last_read_message_id BIGINT NOT NULL DEFAULT 0, PRIMARY KEY (thread_id, user_id));
CREATE INDEX IF NOT EXISTS idx_posts_created_at ON posts(created_at DESC); CREATE INDEX IF NOT EXISTS idx_posts_user_id ON posts(user_id, created_at DESC); CREATE INDEX IF NOT EXISTS idx_posts_reply_to_id ON posts(reply_to_id, created_at DESC); CREATE INDEX IF NOT EXISTS idx_likes_post_id ON likes(post_id); CREATE INDEX IF NOT EXISTS idx_bookmarks_user_id ON bookmarks(user_id, created_at DESC); CREATE INDEX IF NOT EXISTS idx_reposts_post_id ON reposts(post_id); CREATE INDEX IF NOT EXISTS idx_reposts_user_id ON reposts(user_id, created_at DESC); CREATE INDEX IF NOT EXISTS idx_follows_followee_id ON follows(followee_id); CREATE INDEX IF NOT EXISTS idx_notifications_user_id ON notifications(user_id, created_at DESC); CREATE INDEX IF NOT EXISTS idx_post_tags_tag ON post_tags(tag); CREATE INDEX IF NOT EXISTS idx_direct_messages_thread_id ON direct_messages(thread_id, created_at DESC);
"""

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY", "dev-insecure-key"), SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=128 * 1024)
_db_pool = None

def split_sql(script: str):
    return [stmt.strip() for stmt in script.split(';') if stmt.strip()]

def adapt_sql(sql: str) -> str:
    return sql.replace('?', '%s')

def get_pool():
    global _db_pool
    if _db_pool is None:
        _db_pool = SimpleConnectionPool(1, int(os.environ.get('DB_POOL_MAX_CONN', '10')), dsn=DATABASE_URL)
    return _db_pool

class DbWrapper:
    def __init__(self, conn):
        self.conn = conn
    def execute(self, sql, params=()):
        cur = self.conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(adapt_sql(sql), params)
        return cur
    def commit(self):
        self.conn.commit()
    def rollback(self):
        self.conn.rollback()


def get_redis():
    if 'redis_client' not in g:
        g.redis_client = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=1, socket_connect_timeout=1)
    return g.redis_client

def cache_key(prefix: str, *parts):
    return 'monadic:' + prefix + ':' + ':'.join(str(p) for p in parts)

def cache_get_json(key: str):
    try:
        raw = get_redis().get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None

def cache_set_json(key: str, value, ttl: int = 60):
    try:
        get_redis().setex(key, ttl, json.dumps(value))
    except Exception:
        pass

def invalidate_cache_prefixes(*prefixes):
    try:
        r = get_redis()
        for prefix in prefixes:
            for key in r.scan_iter(match=f'monadic:{prefix}:*'):
                r.delete(key)
    except Exception:
        pass

def init_db() -> None:
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    cur = conn.cursor()
    for stmt in split_sql(SCHEMA):
        cur.execute(stmt)
    cur.close()
    conn.close()

def get_db():
    if 'db' not in g:
        g.db = DbWrapper(get_pool().getconn())
    return g.db

@app.teardown_appcontext
def close_db(_exc) -> None:
    db = g.pop('db', None)
    if db is not None:
        try:
            db.rollback()
        except Exception:
            pass
        get_pool().putconn(db.conn)

def query_one(sql: str, params=()):
    return get_db().execute(sql, params).fetchone()

def query_value(sql: str, params=()):
    row = query_one(sql, params)
    if not row:
        return None
    return next(iter(row.values())) if hasattr(row, 'values') else row[0]

def parse_timestamp(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))

init_db()

def initials(name: str) -> str:
    words = [w for w in re.split(r"\s+", (name or "").strip()) if w]
    if not words:
        return "?"
    if len(words) == 1:
        token = words[0][:2]
    else:
        token = words[0][:1] + words[1][:1]
    return token.upper()


@app.template_filter("timeago")
def timeago_filter(value):
    dt = parse_timestamp(value)
    if not dt:
        return ""
    delta = max(int((datetime.now(timezone.utc) - dt).total_seconds()), 0)
    if delta < 60:
        return f"{delta}s"
    minutes = delta // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    days = hours // 24
    if days < 7:
        return f"{days}d"
    weeks = days // 7
    if weeks < 5:
        return f"{weeks}w"
    months = days // 30
    if months < 12:
        return f"{months}mo"
    years = days // 365
    return f"{years}y"


@app.template_filter("datefmt")
def datefmt_filter(value):
    dt = parse_timestamp(value)
    return dt.strftime("%b %d, %Y") if dt else ""


@app.template_filter("excerpt")
def excerpt_filter(value, limit=140):
    text = (value or "").strip().replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 1)].rstrip() + "…"


@app.template_filter("linkify")
def linkify_filter(text):
    text = text or ""
    parts = []
    last = 0
    for match in TOKEN_RE.finditer(text):
        parts.append(html.escape(text[last:match.start()]))
        token = match.group(0)
        if token.startswith("http://") or token.startswith("https://"):
            safe_url = html.escape(token, quote=True)
            label = html.escape(token if len(token) <= 48 else token[:45] + "...")
            parts.append(
                f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">{label}</a>'
            )
        elif token.startswith("@"):
            username = token[1:]
            href = url_for("profile", username=username)
            parts.append(f'<a href="{href}">@{html.escape(username)}</a>')
        else:
            tag = token[1:]
            href = url_for("tag_page", tag=tag.lower())
            parts.append(f'<a href="{href}">#{html.escape(tag)}</a>')
        last = match.end()
    parts.append(html.escape(text[last:]))
    return Markup("".join(parts).replace("\n", "<br>"))


def normalize_url(value: str, max_length: int = 500) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if not re.match(r"^https?://", value, flags=re.IGNORECASE):
        value = "https://" + value
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Please enter a valid URL.")
    return value[:max_length]


def normalize_username(value: str) -> str:
    value = (value or "").strip().lstrip("@").lower()
    if not USERNAME_RE.fullmatch(value):
        raise ValueError("Username must be 3-20 letters, numbers, or underscores.")
    return value


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), PASSWORD_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, iterations, salt, digest = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iterations)
        ).hex()
        return hmac.compare_digest(candidate, digest)
    except Exception:
        return False

def get_user_row_by_id(user_id: int):
    return query_one("SELECT * FROM users WHERE id = ?", (user_id,))


def get_user_row_by_username(username: str):
    try:
        username = normalize_username(username)
    except ValueError:
        return None
    return query_one("SELECT * FROM users WHERE username_lower = ?", (username,))


def build_user(user_or_row, viewer_id=None, include_counts=False):
    if user_or_row is None:
        return None
    row = user_or_row if hasattr(user_or_row, "keys") else get_user_row_by_id(int(user_or_row))
    if row is None:
        return None
    user = {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "bio": row["bio"],
        "location": row["location"],
        "website": row["website"],
        "avatar_url": row["avatar_url"],
        "banner_url": row["banner_url"],
        "created_at": row["created_at"],
        "initials": initials(row["display_name"] or row["username"]),
    }
    user["viewer_is_following"] = False
    if viewer_id and viewer_id != user["id"]:
        user["viewer_is_following"] = (
            query_one(
                "SELECT 1 FROM follows WHERE follower_id = ? AND followee_id = ?",
                (viewer_id, user["id"]),
            )
            is not None
        )
    if include_counts:
        counts = query_one(
            """
            SELECT
              (SELECT COUNT(*) FROM posts WHERE user_id = ?) AS post_count,
              (SELECT COUNT(*) FROM follows WHERE follower_id = ?) AS following_count,
              (SELECT COUNT(*) FROM follows WHERE followee_id = ?) AS followers_count,
              (SELECT COUNT(*) FROM likes l JOIN posts p ON p.id = l.post_id WHERE p.user_id = ?) AS like_received_count
            """,
            (user["id"], user["id"], user["id"], user["id"]),
        )
        user.update(
            {
                "post_count": counts["post_count"],
                "following_count": counts["following_count"],
                "followers_count": counts["followers_count"],
                "like_received_count": counts["like_received_count"],
            }
        )
    return user


def current_user_id():
    return g.current_user["id"] if getattr(g, "current_user", None) else None


def get_current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    row = get_user_row_by_id(user_id)
    if row is None:
        session.pop("user_id", None)
        return None
    return build_user(row)


def csrf_token_value() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(16)
        session["csrf_token"] = token
    return token


def safe_next_url(target: str | None):
    if not target:
        return None
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        if parsed.netloc and parsed.netloc != request.host:
            return None
    path = parsed.path or "/"
    if not path.startswith("/"):
        return None
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return path


def redirect_back(default_endpoint="home", **values):
    target = safe_next_url(request.form.get("next") or request.args.get("next") or request.referrer)
    return redirect(target or url_for(default_endpoint, **values))


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not g.current_user:
            flash("Please log in first.", "error")
            return redirect(url_for("login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


def parse_tags(text: str):
    return sorted({match.group(1).lower() for match in HASHTAG_RE.finditer(text or "")})


def mentioned_user_ids(text: str):
    usernames = sorted({match.group(1).lower() for match in MENTION_RE.finditer(text or "")})
    if not usernames:
        return []
    placeholders = ",".join("?" for _ in usernames)
    rows = get_db().execute(
        f"SELECT id FROM users WHERE username_lower IN ({placeholders})", usernames
    ).fetchall()
    return [row["id"] for row in rows]


def add_notification(user_id: int, actor_user_id: int, kind: str, post_id: int | None = None):
    if not user_id or user_id == actor_user_id:
        return
    get_db().execute(
        "INSERT INTO notifications (user_id, actor_user_id, post_id, kind) VALUES (?, ?, ?, ?)",
        (user_id, actor_user_id, post_id, kind),
    )


def remove_notification(user_id: int, actor_user_id: int, kind: str, post_id: int | None = None):
    if post_id is None:
        get_db().execute(
            "DELETE FROM notifications WHERE user_id = ? AND actor_user_id = ? AND kind = ? AND post_id IS NULL",
            (user_id, actor_user_id, kind),
        )
    else:
        get_db().execute(
            "DELETE FROM notifications WHERE user_id = ? AND actor_user_id = ? AND kind = ? AND post_id = ?",
            (user_id, actor_user_id, kind, post_id),
        )


def attach_tags_to_post(post_id: int, body: str):
    for tag in parse_tags(body):
        get_db().execute(
            "INSERT INTO post_tags (post_id, tag) VALUES (?, ?) ON CONFLICT DO NOTHING", (post_id, tag)
        )


def build_post_summary(post_id: int):
    row = query_one("SELECT * FROM posts WHERE id = ?", (post_id,))
    if row is None:
        return {"deleted": True}
    return {
        "id": row["id"],
        "body": row["body"],
        "image_url": row["image_url"],
        "created_at": row["created_at"],
        "author": build_user(row["user_id"]),
        "deleted": False,
    }


def build_post(post_id: int, viewer_id=None, include_quote=True):
    row = query_one("SELECT * FROM posts WHERE id = ?", (post_id,))
    if row is None:
        return None
    counts = query_one(
        """
        SELECT
          (SELECT COUNT(*) FROM likes WHERE post_id = ?) AS like_count,
          (SELECT COUNT(*) FROM reposts WHERE post_id = ?) AS repost_count,
          (SELECT COUNT(*) FROM posts WHERE reply_to_id = ?) AS reply_count
        """,
        (post_id, post_id, post_id),
    )
    viewer_liked = False
    viewer_reposted = False
    viewer_bookmarked = False
    if viewer_id:
        flags = query_one(
            """
            SELECT
              EXISTS(SELECT 1 FROM likes WHERE user_id = ? AND post_id = ?) AS liked,
              EXISTS(SELECT 1 FROM reposts WHERE user_id = ? AND post_id = ?) AS reposted,
              EXISTS(SELECT 1 FROM bookmarks WHERE user_id = ? AND post_id = ?) AS bookmarked
            """,
            (viewer_id, post_id, viewer_id, post_id, viewer_id, post_id),
        )
        viewer_liked = bool(flags["liked"])
        viewer_reposted = bool(flags["reposted"])
        viewer_bookmarked = bool(flags["bookmarked"])
    reply_to_user = None
    if row["reply_to_id"]:
        parent = query_one("SELECT user_id FROM posts WHERE id = ?", (row["reply_to_id"],))
        if parent:
            reply_to_user = build_user(parent["user_id"])
    quote_post = None
    if include_quote and row["quote_post_id"]:
        quote_post = build_post_summary(row["quote_post_id"])
    return {
        "id": row["id"],
        "body": row["body"],
        "image_url": row["image_url"],
        "reply_to_id": row["reply_to_id"],
        "quote_post_id": row["quote_post_id"],
        "created_at": row["created_at"],
        "author": build_user(row["user_id"]),
        "reply_to_user": reply_to_user,
        "quote_post": quote_post,
        "like_count": counts["like_count"],
        "repost_count": counts["repost_count"],
        "reply_count": counts["reply_count"],
        "viewer_liked": viewer_liked,
        "viewer_reposted": viewer_reposted,
        "viewer_bookmarked": viewer_bookmarked,
        "can_delete": viewer_id == row["user_id"],
    }


def build_activity_list(rows, viewer_id=None):
    activities = []
    for row in rows:
        post = build_post(row["post_id"], viewer_id)
        if post is None:
            continue
        activities.append(
            {
                "kind": row["activity_kind"],
                "activity_at": row["activity_at"],
                "actor": build_user(row["actor_user_id"]) if row["actor_user_id"] else None,
                "post": post,
            }
        )
    return activities


def activities_from_post_ids(post_ids, viewer_id=None):
    activities = []
    for post_id in post_ids:
        post = build_post(post_id, viewer_id)
        if post is not None:
            activities.append(
                {"kind": "post", "activity_at": post["created_at"], "actor": None, "post": post}
            )
    return activities


def latest_feed(limit=30, viewer_id=None):
    rows = get_db().execute(
        """
        SELECT 'post' AS activity_kind, id AS post_id, created_at AS activity_at, NULL AS actor_user_id
        FROM posts
        WHERE reply_to_id IS NULL
        UNION ALL
        SELECT 'repost' AS activity_kind, post_id, created_at, user_id
        FROM reposts
        ORDER BY activity_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return build_activity_list(rows, viewer_id)


def following_feed(user_id: int, limit=30):
    rows = get_db().execute(
        """
        SELECT 'post' AS activity_kind, id AS post_id, created_at AS activity_at, NULL AS actor_user_id
        FROM posts
        WHERE reply_to_id IS NULL
          AND (user_id = ? OR user_id IN (SELECT followee_id FROM follows WHERE follower_id = ?))
        UNION ALL
        SELECT 'repost' AS activity_kind, post_id, created_at, user_id
        FROM reposts
        WHERE user_id = ? OR user_id IN (SELECT followee_id FROM follows WHERE follower_id = ?)
        ORDER BY activity_at DESC
        LIMIT ?
        """,
        (user_id, user_id, user_id, user_id, limit),
    ).fetchall()
    return build_activity_list(rows, user_id)


def profile_posts_feed(user_id: int, viewer_id=None, limit=40):
    rows = get_db().execute(
        """
        SELECT 'post' AS activity_kind, id AS post_id, created_at AS activity_at, NULL AS actor_user_id
        FROM posts
        WHERE user_id = ? AND reply_to_id IS NULL
        UNION ALL
        SELECT 'repost' AS activity_kind, post_id, created_at, user_id
        FROM reposts
        WHERE user_id = ?
        ORDER BY activity_at DESC
        LIMIT ?
        """,
        (user_id, user_id, limit),
    ).fetchall()
    return build_activity_list(rows, viewer_id)


def profile_replies_feed(user_id: int, viewer_id=None, limit=40):
    rows = get_db().execute(
        "SELECT id FROM posts WHERE user_id = ? AND reply_to_id IS NOT NULL ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return activities_from_post_ids([row["id"] for row in rows], viewer_id)


def profile_media_feed(user_id: int, viewer_id=None, limit=40):
    rows = get_db().execute(
        "SELECT id FROM posts WHERE user_id = ? AND image_url != '' ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return activities_from_post_ids([row["id"] for row in rows], viewer_id)


def liked_posts_feed(user_id: int, viewer_id=None, limit=40):
    rows = get_db().execute(
        "SELECT post_id FROM likes WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return activities_from_post_ids([row["post_id"] for row in rows], viewer_id)

def bookmarked_posts_feed(user_id: int, limit=40):
    rows = get_db().execute(
        "SELECT post_id FROM bookmarks WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return activities_from_post_ids([row["post_id"] for row in rows], user_id)


def tag_posts_feed(tag: str, viewer_id=None, limit=40):
    rows = get_db().execute(
        """
        SELECT p.id
        FROM posts p
        JOIN post_tags t ON t.post_id = p.id
        WHERE t.tag = ?
        ORDER BY p.created_at DESC
        LIMIT ?
        """,
        (tag, limit),
    ).fetchall()
    return activities_from_post_ids([row["id"] for row in rows], viewer_id)


def popular_feed(viewer_id=None, limit=12):
    key = cache_key("popular", limit)
    post_ids = cache_get_json(key)
    if post_ids is None:
        rows = get_db().execute(
            """
            SELECT p.id
            FROM posts p
            WHERE p.reply_to_id IS NULL
              AND p.created_at >= NOW() - INTERVAL '14 days'
            ORDER BY (
                (SELECT COUNT(*) FROM likes l WHERE l.post_id = p.id) * 2 +
                (SELECT COUNT(*) FROM reposts r WHERE r.post_id = p.id) * 3 +
                (SELECT COUNT(*) FROM posts rp WHERE rp.reply_to_id = p.id)
            ) DESC,
            p.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        post_ids = [row["id"] for row in rows]
        cache_set_json(key, post_ids, 60)
    return activities_from_post_ids(post_ids, viewer_id)


def trending_tags(limit=5):
    key = cache_key("trending", limit)
    cached = cache_get_json(key)
    if cached is not None:
        return cached
    rows = get_db().execute(
        """
        SELECT t.tag, COUNT(*) AS uses
        FROM post_tags t
        JOIN posts p ON p.id = t.post_id
        WHERE p.created_at >= NOW() - INTERVAL '14 days'
        GROUP BY t.tag
        ORDER BY uses DESC, t.tag ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    payload = [{"tag": row["tag"], "uses": int(row["uses"])} for row in rows]
    cache_set_json(key, payload, 60)
    return payload


def suggested_users(viewer_id=None, limit=5):
    if viewer_id:
        rows = get_db().execute(
            """
            SELECT *
            FROM users
            WHERE id != ?
              AND id NOT IN (SELECT followee_id FROM follows WHERE follower_id = ?)
            ORDER BY (SELECT COUNT(*) FROM follows f WHERE f.followee_id = users.id) DESC, created_at DESC
            LIMIT ?
            """,
            (viewer_id, viewer_id, limit),
        ).fetchall()
    else:
        rows = get_db().execute(
            """
            SELECT *
            FROM users
            ORDER BY (SELECT COUNT(*) FROM follows f WHERE f.followee_id = users.id) DESC, created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [build_user(row, viewer_id=viewer_id, include_counts=True) for row in rows]


def unread_notification_count(user_id: int) -> int:
    return int(
        query_value(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (user_id,)
        )
        or 0
    )


def unread_dm_count(user_id: int) -> int:
    return int(
        query_value(
            """
            SELECT COUNT(*)
            FROM direct_threads t
            WHERE (t.user_a_id = ? OR t.user_b_id = ?)
              AND EXISTS (
                  SELECT 1
                  FROM direct_messages m
                  WHERE m.thread_id = t.id
                    AND m.sender_user_id != ?
                    AND m.id > COALESCE(
                        (SELECT last_read_message_id FROM direct_reads r WHERE r.thread_id = t.id AND r.user_id = ?),
                        0
                    )
              )
            """,
            (user_id, user_id, user_id, user_id),
        )
        or 0
    )


def build_notifications(user_id: int, limit=80):
    rows = get_db().execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "created_at": row["created_at"],
                "read_at": row["read_at"],
                "actor": build_user(row["actor_user_id"]),
                "post": build_post_summary(row["post_id"]) if row["post_id"] else None,
            }
        )
    return items


def pair_ids(a: int, b: int):
    return (a, b) if a < b else (b, a)


def find_or_create_thread(user_a: int, user_b: int) -> int:
    left, right = pair_ids(user_a, user_b)
    existing = query_one(
        "SELECT id FROM direct_threads WHERE user_a_id = ? AND user_b_id = ?", (left, right)
    )
    if existing:
        return existing["id"]
    db = get_db()
    cursor = db.execute(
        "INSERT INTO direct_threads (user_a_id, user_b_id) VALUES (?, ?) RETURNING id", (left, right)
    )
    thread_id = cursor.fetchone()["id"]
    db.execute(
        "INSERT INTO direct_reads (thread_id, user_id, last_read_message_id) VALUES (?, ?, 0)",
        (thread_id, left),
    )
    db.execute(
        "INSERT INTO direct_reads (thread_id, user_id, last_read_message_id) VALUES (?, ?, 0)",
        (thread_id, right),
    )
    db.commit()
    return thread_id


def get_thread_for_user(thread_id: int, user_id: int):
    row = query_one(
        "SELECT * FROM direct_threads WHERE id = ? AND (user_a_id = ? OR user_b_id = ?)",
        (thread_id, user_id, user_id),
    )
    if not row:
        return None
    other_user_id = row["user_b_id"] if row["user_a_id"] == user_id else row["user_a_id"]
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "other_user_id": other_user_id,
    }


def send_direct_message(thread_id: int, sender_user_id: int, body: str):
    body = (body or "").strip()
    if not body:
        raise ValueError("Message cannot be empty.")
    if len(body) > MAX_DM_LENGTH:
        raise ValueError(f"Messages are limited to {MAX_DM_LENGTH} characters.")
    if not get_thread_for_user(thread_id, sender_user_id):
        raise ValueError("You cannot post in that thread.")
    db = get_db()
    cursor = db.execute(
        "INSERT INTO direct_messages (thread_id, sender_user_id, body) VALUES (?, ?, ?) RETURNING id",
        (thread_id, sender_user_id, body),
    )
    message_id = cursor.fetchone()["id"]
    db.execute("UPDATE direct_threads SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (thread_id,))
    db.execute(
        "UPDATE direct_reads SET last_read_message_id = ? WHERE thread_id = ? AND user_id = ?",
        (message_id, thread_id, sender_user_id),
    )
    db.commit()
    return message_id


def mark_thread_read(thread_id: int, user_id: int):
    last_id = query_value("SELECT MAX(id) FROM direct_messages WHERE thread_id = ?", (thread_id,)) or 0
    get_db().execute(
        "UPDATE direct_reads SET last_read_message_id = ? WHERE thread_id = ? AND user_id = ?",
        (last_id, thread_id, user_id),
    )
    get_db().commit()


def build_message_threads(user_id: int, limit=50):
    rows = get_db().execute(
        "SELECT * FROM direct_threads WHERE user_a_id = ? OR user_b_id = ? ORDER BY updated_at DESC LIMIT ?",
        (user_id, user_id, limit),
    ).fetchall()
    threads = []
    for row in rows:
        other_user_id = row["user_b_id"] if row["user_a_id"] == user_id else row["user_a_id"]
        last_message = query_one(
            "SELECT * FROM direct_messages WHERE thread_id = ? ORDER BY id DESC LIMIT 1", (row["id"],)
        )
        latest_other_id = query_value(
            "SELECT MAX(id) FROM direct_messages WHERE thread_id = ? AND sender_user_id != ?",
            (row["id"], user_id),
        ) or 0
        last_read = query_value(
            "SELECT last_read_message_id FROM direct_reads WHERE thread_id = ? AND user_id = ?",
            (row["id"], user_id),
        ) or 0
        threads.append(
            {
                "id": row["id"],
                "other_user": build_user(other_user_id, viewer_id=user_id),
                "last_message_excerpt": (last_message["body"] if last_message else "No messages yet."),
                "updated_at": last_message["created_at"] if last_message else row["updated_at"],
                "unread": latest_other_id > last_read,
            }
        )
    return threads


def build_thread_messages(thread_id: int):
    rows = get_db().execute(
        "SELECT * FROM direct_messages WHERE thread_id = ? ORDER BY id ASC", (thread_id,)
    ).fetchall()
    return [
        {
            "id": row["id"],
            "body": row["body"],
            "created_at": row["created_at"],
            "sender": build_user(row["sender_user_id"]),
        }
        for row in rows
    ]


def create_post(user_id: int, body: str, image_url: str = "", reply_to_id=None, quote_post_id=None):
    body = (body or "").strip()
    image_url = normalize_url(image_url, max_length=500) if image_url else ""
    if len(body) > MAX_POST_LENGTH:
        raise ValueError(f"Posts are limited to {MAX_POST_LENGTH} characters.")
    if not body and not image_url and not quote_post_id:
        raise ValueError("Your post is empty.")
    reply_row = None
    quote_row = None
    if reply_to_id:
        reply_row = query_one("SELECT id, user_id FROM posts WHERE id = ?", (reply_to_id,))
        if reply_row is None:
            raise ValueError("That reply target no longer exists.")
    if quote_post_id:
        quote_row = query_one("SELECT id, user_id FROM posts WHERE id = ?", (quote_post_id,))
        if quote_row is None:
            raise ValueError("That quoted post no longer exists.")
    db = get_db()
    cursor = db.execute(
        "INSERT INTO posts (user_id, body, image_url, reply_to_id, quote_post_id) VALUES (?, ?, ?, ?, ?) RETURNING id",
        (user_id, body, image_url, reply_to_id, quote_post_id),
    )
    post_id = cursor.fetchone()["id"]
    attach_tags_to_post(post_id, body)
    notified = {user_id}
    if reply_row and reply_row["user_id"] not in notified:
        add_notification(reply_row["user_id"], user_id, "reply", post_id)
        notified.add(reply_row["user_id"])
    if quote_row and quote_row["user_id"] not in notified:
        add_notification(quote_row["user_id"], user_id, "quote", post_id)
        notified.add(quote_row["user_id"])
    for mentioned_user_id in mentioned_user_ids(body):
        if mentioned_user_id not in notified:
            add_notification(mentioned_user_id, user_id, "mention", post_id)
            notified.add(mentioned_user_id)
    db.commit()
    invalidate_cache_prefixes("popular", "trending")
    return post_id

@app.before_request
def prepare_request_context():
    csrf_token_value()
    g.current_user = get_current_user()
    if request.method == "POST":
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if token != session.get("csrf_token"):
            abort(400, description="Invalid CSRF token.")


@app.context_processor
def inject_template_context():
    here = request.full_path[:-1] if request.full_path.endswith("?") else request.full_path
    return {
        "site_name": SITE_NAME,
        "current_user": g.current_user,
        "current_path": here,
        "csrf_token": csrf_token_value,
        "nav_notification_count": unread_notification_count(g.current_user["id"]) if g.current_user else 0,
        "nav_dm_count": unread_dm_count(g.current_user["id"]) if g.current_user else 0,
        "sidebar_trends": trending_tags(6),
        "sidebar_suggestions": suggested_users(current_user_id(), 6),
    }


@app.route("/health")
def health():
    return "ok\n", 200, {"Content-Type": "text/plain; charset=utf-8"}

@app.route("/ready")
def ready():
    try:
        query_value("SELECT 1")
        get_redis().ping()
        return "ready\n", 200, {"Content-Type": "text/plain; charset=utf-8"}
    except Exception as exc:
        return f"not ready: {exc}\n", 503, {"Content-Type": "text/plain; charset=utf-8"}


@app.route("/")
def home():
    feed = request.args.get("feed", "for-you")
    if feed not in {"for-you", "following"}:
        feed = "for-you"
    if feed == "following" and not g.current_user:
        flash("Log in to see a following feed.", "info")
        return redirect(url_for("login", next=url_for("home", feed="following")))
    activities = (
        following_feed(g.current_user["id"], 30)
        if g.current_user and feed == "following"
        else latest_feed(30, current_user_id())
    )
    return render_template("home.html", page_title="Home", feed=feed, activities=activities)


@app.route("/explore")
def explore():
    viewer_id = current_user_id()
    return render_template(
        "explore.html",
        page_title="Explore",
        popular_activities=popular_feed(viewer_id, 12),
        latest_activities=latest_feed(16, viewer_id),
    )


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    viewer_id = current_user_id()
    users = []
    activities = []
    tags = []
    if q:
        needle = f"%{q.lower()}%"
        exact = q.lstrip("@").lstrip("#").lower()
        user_rows = get_db().execute(
            """
            SELECT *
            FROM users
            WHERE username_lower LIKE ? OR lower(display_name) LIKE ?
            ORDER BY CASE WHEN username_lower = ? THEN 0 ELSE 1 END,
                     (SELECT COUNT(*) FROM follows f WHERE f.followee_id = users.id) DESC,
                     created_at DESC
            LIMIT 12
            """,
            (needle, needle, exact),
        ).fetchall()
        users = [build_user(row, viewer_id=viewer_id, include_counts=True) for row in user_rows]
        post_rows = get_db().execute(
            "SELECT id FROM posts WHERE lower(body) LIKE ? ORDER BY created_at DESC LIMIT 25", (needle,)
        ).fetchall()
        activities = activities_from_post_ids([row["id"] for row in post_rows], viewer_id)
        tags = [
            {"tag": row["tag"], "uses": row["uses"]}
            for row in get_db()
            .execute(
                "SELECT tag, COUNT(*) AS uses FROM post_tags WHERE tag LIKE ? GROUP BY tag ORDER BY uses DESC, tag ASC LIMIT 12",
                (f"%{exact}%",),
            )
            .fetchall()
        ]
    return render_template(
        "search.html",
        page_title="Search",
        q=q,
        users=users,
        activities=activities,
        tags=tags,
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.current_user:
        return redirect(url_for("home"))
    if request.method == "POST":
        username_raw = request.form.get("username", "")
        display_name = (request.form.get("display_name") or "").strip()[:40]
        password = request.form.get("password", "")
        try:
            username = normalize_username(username_raw)
            if not display_name:
                raise ValueError("Display name is required.")
            if len(password) < 8:
                raise ValueError("Use a password with at least 8 characters.")
            db = get_db()
            cursor = db.execute(
                "INSERT INTO users (username, username_lower, display_name, password_hash) VALUES (?, ?, ?, ?) RETURNING id",
                (username, username, display_name, hash_password(password)),
            )
            session["user_id"] = cursor.fetchone()["id"]
            db.commit()
            flash(f"Welcome to {SITE_NAME}, @{username}!", "success")
            return redirect(safe_next_url(request.form.get("next")) or url_for("home"))
        except ValueError as exc:
            flash(str(exc), "error")
        except psycopg2.IntegrityError:
            get_db().rollback()
            flash("That username is already taken.", "error")
    return render_template("auth.html", page_title="Create account", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.current_user:
        return redirect(url_for("home"))
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        user_row = get_user_row_by_username(username)
        if user_row and verify_password(password, user_row["password_hash"]):
            session["user_id"] = user_row["id"]
            flash(f"Welcome back, @{user_row['username']}", "success")
            return redirect(safe_next_url(request.form.get("next")) or url_for("home"))
        flash("Invalid username or password.", "error")
    return render_template("auth.html", page_title="Log in", mode="login")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("home"))


@app.route("/compose", methods=["POST"])
@login_required
def compose():
    next_target = safe_next_url(request.form.get("next")) or url_for("home")
    reply_to_id = request.form.get("reply_to_id") or None
    quote_post_id = request.form.get("quote_post_id") or None
    try:
        reply_to_id = int(reply_to_id) if reply_to_id else None
        quote_post_id = int(quote_post_id) if quote_post_id else None
        post_id = create_post(
            g.current_user["id"],
            request.form.get("body", ""),
            request.form.get("image_url", ""),
            reply_to_id=reply_to_id,
            quote_post_id=quote_post_id,
        )
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(next_target)
    if reply_to_id:
        flash("Reply sent.", "success")
        return redirect(url_for("post_detail", post_id=reply_to_id))
    if quote_post_id or request.form.get("redirect_to_post") == "1":
        flash("Post published.", "success")
        return redirect(url_for("post_detail", post_id=post_id))
    flash("Post published.", "success")
    return redirect(next_target)


@app.route("/p/<int:post_id>")
def post_detail(post_id: int):
    viewer_id = current_user_id()
    post = build_post(post_id, viewer_id)
    if post is None:
        abort(404)
    ancestors = []
    parent_id = post["reply_to_id"]
    while parent_id:
        parent = build_post(parent_id, viewer_id)
        if parent is None:
            break
        ancestors.append(parent)
        parent_id = parent["reply_to_id"]
    ancestors.reverse()
    reply_rows = get_db().execute(
        "SELECT id FROM posts WHERE reply_to_id = ? ORDER BY created_at ASC LIMIT 60", (post_id,)
    ).fetchall()
    replies = activities_from_post_ids([row["id"] for row in reply_rows], viewer_id)
    return render_template(
        "post_detail.html",
        page_title="Post",
        post=post,
        ancestors=ancestors,
        replies=replies,
    )


@app.route("/p/<int:post_id>/quote")
@login_required
def quote_post(post_id: int):
    target_post = build_post(post_id, current_user_id())
    if target_post is None:
        abort(404)
    return render_template("quote.html", page_title="Quote post", target_post=target_post)


@app.route("/p/<int:post_id>/like", methods=["POST"])
@login_required
def like_toggle(post_id: int):
    post = query_one("SELECT user_id FROM posts WHERE id = ?", (post_id,))
    if not post:
        abort(404)
    db = get_db()
    existing = query_one("SELECT 1 FROM likes WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id))
    if existing:
        db.execute("DELETE FROM likes WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id))
        remove_notification(post["user_id"], g.current_user["id"], "like", post_id)
        flash("Like removed.", "info")
    else:
        db.execute("INSERT INTO likes (user_id, post_id) VALUES (?, ?)", (g.current_user["id"], post_id))
        add_notification(post["user_id"], g.current_user["id"], "like", post_id)
        flash("Post liked.", "success")
    db.commit()
    invalidate_cache_prefixes("popular", "trending")
    return redirect_back("post_detail", post_id=post_id)


@app.route("/p/<int:post_id>/repost", methods=["POST"])
@login_required
def repost_toggle(post_id: int):
    post = query_one("SELECT user_id FROM posts WHERE id = ?", (post_id,))
    if not post:
        abort(404)
    db = get_db()
    existing = query_one(
        "SELECT 1 FROM reposts WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id)
    )
    if existing:
        db.execute("DELETE FROM reposts WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id))
        remove_notification(post["user_id"], g.current_user["id"], "repost", post_id)
        flash("Repost removed.", "info")
    else:
        db.execute("INSERT INTO reposts (user_id, post_id) VALUES (?, ?)", (g.current_user["id"], post_id))
        add_notification(post["user_id"], g.current_user["id"], "repost", post_id)
        flash("Reposted.", "success")
    db.commit()
    invalidate_cache_prefixes("popular", "trending")
    return redirect_back("post_detail", post_id=post_id)


@app.route("/p/<int:post_id>/bookmark", methods=["POST"])
@login_required
def bookmark_toggle(post_id: int):
    if not query_one("SELECT 1 FROM posts WHERE id = ?", (post_id,)):
        abort(404)
    db = get_db()
    existing = query_one(
        "SELECT 1 FROM bookmarks WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id)
    )
    if existing:
        db.execute(
            "DELETE FROM bookmarks WHERE user_id = ? AND post_id = ?", (g.current_user["id"], post_id)
        )
        flash("Removed from bookmarks.", "info")
    else:
        db.execute(
            "INSERT INTO bookmarks (user_id, post_id) VALUES (?, ?)", (g.current_user["id"], post_id)
        )
        flash("Saved to bookmarks.", "success")
    db.commit()
    return redirect_back("post_detail", post_id=post_id)


@app.route("/p/<int:post_id>/delete", methods=["POST"])
@login_required
def delete_post(post_id: int):
    row = query_one("SELECT user_id FROM posts WHERE id = ?", (post_id,))
    if row is None:
        abort(404)
    if row["user_id"] != g.current_user["id"]:
        abort(403)
    get_db().execute("DELETE FROM posts WHERE id = ?", (post_id,))
    get_db().commit()
    invalidate_cache_prefixes("popular", "trending")
    flash("Post deleted.", "info")
    return redirect_back("home")

@app.route("/@<username>")
def legacy_profile(username: str):
    return redirect(url_for("profile", username=username), code=301)


@app.route("/u/<username>")
def profile(username: str):
    viewer_id = current_user_id()
    row = get_user_row_by_username(username)
    if row is None:
        abort(404)
    profile_user = build_user(row, viewer_id=viewer_id, include_counts=True)
    tab = request.args.get("tab", "posts")
    if tab not in {"posts", "replies", "media", "likes"}:
        tab = "posts"
    if tab == "posts":
        activities = profile_posts_feed(profile_user["id"], viewer_id)
    elif tab == "replies":
        activities = profile_replies_feed(profile_user["id"], viewer_id)
    elif tab == "media":
        activities = profile_media_feed(profile_user["id"], viewer_id)
    else:
        activities = liked_posts_feed(profile_user["id"], viewer_id)
    return render_template(
        "profile.html",
        page_title=f"@{profile_user['username']}",
        profile_user=profile_user,
        tab=tab,
        activities=activities,
    )


@app.route("/u/<username>/followers")
def followers_page(username: str):
    viewer_id = current_user_id()
    row = get_user_row_by_username(username)
    if row is None:
        abort(404)
    profile_user = build_user(row, viewer_id=viewer_id, include_counts=True)
    user_rows = get_db().execute(
        """
        SELECT u.*
        FROM users u
        JOIN follows f ON f.follower_id = u.id
        WHERE f.followee_id = ?
        ORDER BY f.created_at DESC
        LIMIT 100
        """,
        (profile_user["id"],),
    ).fetchall()
    users = [build_user(item, viewer_id=viewer_id, include_counts=True) for item in user_rows]
    return render_template(
        "user_list.html",
        page_title="Followers",
        profile_user=profile_user,
        users=users,
        list_kind="followers",
    )


@app.route("/u/<username>/following")
def following_page(username: str):
    viewer_id = current_user_id()
    row = get_user_row_by_username(username)
    if row is None:
        abort(404)
    profile_user = build_user(row, viewer_id=viewer_id, include_counts=True)
    user_rows = get_db().execute(
        """
        SELECT u.*
        FROM users u
        JOIN follows f ON f.followee_id = u.id
        WHERE f.follower_id = ?
        ORDER BY f.created_at DESC
        LIMIT 100
        """,
        (profile_user["id"],),
    ).fetchall()
    users = [build_user(item, viewer_id=viewer_id, include_counts=True) for item in user_rows]
    return render_template(
        "user_list.html",
        page_title="Following",
        profile_user=profile_user,
        users=users,
        list_kind="following",
    )


@app.route("/u/<username>/follow", methods=["POST"])
@login_required
def follow_toggle(username: str):
    row = get_user_row_by_username(username)
    if row is None:
        abort(404)
    target = build_user(row, viewer_id=g.current_user["id"], include_counts=True)
    if target["id"] == g.current_user["id"]:
        flash("You cannot follow yourself.", "error")
        return redirect_back("profile", username=target["username"])
    db = get_db()
    existing = query_one(
        "SELECT 1 FROM follows WHERE follower_id = ? AND followee_id = ?",
        (g.current_user["id"], target["id"]),
    )
    if existing:
        db.execute(
            "DELETE FROM follows WHERE follower_id = ? AND followee_id = ?",
            (g.current_user["id"], target["id"]),
        )
        remove_notification(target["id"], g.current_user["id"], "follow")
        flash(f"Unfollowed @{target['username']}.", "info")
    else:
        db.execute(
            "INSERT INTO follows (follower_id, followee_id) VALUES (?, ?)",
            (g.current_user["id"], target["id"]),
        )
        add_notification(target["id"], g.current_user["id"], "follow")
        flash(f"Now following @{target['username']}.", "success")
    db.commit()
    return redirect_back("profile", username=target["username"])


@app.route("/notifications")
@login_required
def notifications_page():
    items = build_notifications(g.current_user["id"], 80)
    get_db().execute(
        "UPDATE notifications SET read_at = CURRENT_TIMESTAMP WHERE user_id = ? AND read_at IS NULL",
        (g.current_user["id"],),
    )
    get_db().commit()
    return render_template("notifications.html", page_title="Notifications", notifications=items)


@app.route("/bookmarks")
@login_required
def bookmarks_page():
    return render_template(
        "bookmarks.html",
        page_title="Bookmarks",
        activities=bookmarked_posts_feed(g.current_user["id"], 60),
    )


@app.route("/tags/<tag>")
def tag_page(tag: str):
    clean_tag = re.sub(r"[^A-Za-z0-9_]", "", tag.lower())
    if not clean_tag:
        abort(404)
    count = int(query_value("SELECT COUNT(*) FROM post_tags WHERE tag = ?", (clean_tag,)) or 0)
    return render_template(
        "tag.html",
        page_title=f"#{clean_tag}",
        tag=clean_tag,
        usage_count=count,
        activities=tag_posts_feed(clean_tag, current_user_id(), 50),
    )


@app.route("/settings/profile", methods=["GET", "POST"])
@login_required
def profile_settings():
    if request.method == "POST":
        try:
            username = normalize_username(request.form.get("username", g.current_user["username"]))
            display_name = (request.form.get("display_name") or "").strip()[:40]
            if not display_name:
                raise ValueError("Display name is required.")
            bio = (request.form.get("bio") or "").strip()[:MAX_BIO_LENGTH]
            location = (request.form.get("location") or "").strip()[:80]
            website = normalize_url(request.form.get("website", ""), max_length=200) if request.form.get("website") else ""
            avatar_url = normalize_url(request.form.get("avatar_url", ""), max_length=500) if request.form.get("avatar_url") else ""
            banner_url = normalize_url(request.form.get("banner_url", ""), max_length=500) if request.form.get("banner_url") else ""
            get_db().execute(
                """
                UPDATE users
                SET username = ?, username_lower = ?, display_name = ?, bio = ?, location = ?, website = ?, avatar_url = ?, banner_url = ?
                WHERE id = ?
                """,
                (
                    username,
                    username,
                    display_name,
                    bio,
                    location,
                    website,
                    avatar_url,
                    banner_url,
                    g.current_user["id"],
                ),
            )
            get_db().commit()
            flash("Profile updated.", "success")
            return redirect(url_for("profile", username=username))
        except ValueError as exc:
            flash(str(exc), "error")
        except psycopg2.IntegrityError:
            get_db().rollback()
            flash("That username is already taken.", "error")
    fresh_user = build_user(g.current_user["id"], viewer_id=g.current_user["id"], include_counts=True)
    return render_template("settings.html", page_title="Settings", profile_user=fresh_user)


@app.route("/settings/password", methods=["POST"])
@login_required
def password_settings():
    row = get_user_row_by_id(g.current_user["id"])
    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")
    if not verify_password(current_password, row["password_hash"]):
        flash("Your current password was incorrect.", "error")
        return redirect(url_for("profile_settings"))
    if len(new_password) < 8:
        flash("New password must be at least 8 characters long.", "error")
        return redirect(url_for("profile_settings"))
    if new_password != confirm_password:
        flash("New passwords did not match.", "error")
        return redirect(url_for("profile_settings"))
    get_db().execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(new_password), g.current_user["id"]),
    )
    get_db().commit()
    flash("Password updated.", "success")
    return redirect(url_for("profile_settings"))


@app.route("/messages")
@login_required
def messages_page():
    return render_template(
        "messages.html",
        page_title="Messages",
        threads=build_message_threads(g.current_user["id"], 60),
        prefill_to=(request.args.get("to") or "").strip(),
    )


@app.route("/messages/start", methods=["POST"])
@login_required
def start_message():
    username = request.form.get("username", "")
    body = request.form.get("body", "")
    user_row = get_user_row_by_username(username)
    if user_row is None:
        flash("That user could not be found.", "error")
        return redirect(url_for("messages_page"))
    if user_row["id"] == g.current_user["id"]:
        flash("You cannot message yourself.", "error")
        return redirect(url_for("messages_page"))
    thread_id = find_or_create_thread(g.current_user["id"], user_row["id"])
    if body.strip():
        try:
            send_direct_message(thread_id, g.current_user["id"], body)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("messages_page", to=user_row["username"]))
    return redirect(url_for("message_thread", thread_id=thread_id))


@app.route("/messages/<int:thread_id>", methods=["GET", "POST"])
@login_required
def message_thread(thread_id: int):
    thread = get_thread_for_user(thread_id, g.current_user["id"])
    if thread is None:
        abort(404)
    if request.method == "POST":
        try:
            send_direct_message(thread_id, g.current_user["id"], request.form.get("body", ""))
            flash("Message sent.", "success")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect(url_for("message_thread", thread_id=thread_id))
    other_user = build_user(thread["other_user_id"], viewer_id=g.current_user["id"], include_counts=True)
    messages = build_thread_messages(thread_id)
    mark_thread_read(thread_id, g.current_user["id"])
    return render_template(
        "message_thread.html",
        page_title=f"DMs with @{other_user['username']}",
        thread=thread,
        other_user=other_user,
        messages=messages,
    )


@app.errorhandler(400)
def bad_request(error):
    return (
        render_template(
            "error.html",
            page_title="Bad request",
            code=400,
            message=getattr(error, "description", "Bad request."),
        ),
        400,
    )


@app.errorhandler(403)
def forbidden(_error):
    return (
        render_template(
            "error.html",
            page_title="Forbidden",
            code=403,
            message="You do not have permission to do that.",
        ),
        403,
    )


@app.errorhandler(404)
def not_found(_error):
    return (
        render_template(
            "error.html",
            page_title="Not found",
            code=404,
            message="That page could not be found.",
        ),
        404,
    )


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietRequestHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        print("%s - - [%s] %s" % (self.address_string(), self.log_date_time_string(), format % args))


def main():
    init_db()
    print(f"Serving {SITE_NAME} on http://{HOST}:{PORT} using Postgres and Redis")
    server = make_server(
        HOST,
        PORT,
        app,
        server_class=ThreadedWSGIServer,
        handler_class=QuietRequestHandler,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
