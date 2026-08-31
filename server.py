#!/usr/bin/env python3
"""X 清单监控站 — 每天抓取清单中 AI builders 的最新推文并在网页上浏览。
零第三方依赖:Python 标准库 + SQLite。运行: python3 server.py  (默认端口 8787)
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RE_RT = re.compile(r"^RT (@[A-Za-z0-9_]{2,15}): ?")
ROOT = Path(__file__).resolve().parent
DB = ROOT / "data.db"
HTML = ROOT / "index.html"
PORT = int(os.environ.get("PORT", "8787"))

def _load_dotenv():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip())
_load_dotenv()

API_KEY = os.environ.get("RAPIDAPI_KEY", "")
API_HOST = os.environ.get("RAPIDAPI_HOST", "twitter-api45.p.rapidapi.com")
if not API_KEY:
    raise SystemExit("缺少 RAPIDAPI_KEY:请设置环境变量或在 .env 文件中配置")

# 每月硬上限 1000 次;留出缓冲,到 950 停止自动刷新
QUOTA_SOFT_LIMIT = 950
QUOTA_HARD_LIMIT = 1000
PER_PAGE = 20

# 监控名单 (handle, 分类, 是否每日自动跟踪)
# 每日跟踪 N 个账号 ≈ N*30 次/月,免费额度 1000/月
SEED = [
    ("karpathy", "大佬", 1), ("gdb", "大佬", 1), ("sama", "大佬", 1),
    ("miramurati", "大佬", 1), ("ilyasut", "大佬", 1), ("demishassabis", "大佬", 1),
    ("janleike", "大佬", 1), ("AndrewYNg", "大佬", 1),
    ("steipete", "实战派", 1), ("thdxr", "实战派", 1), ("jxnlco", "实战派", 1),
    ("romainhuet", "实战派", 1), ("charliermarsh", "实战派", 1), ("AriX", "实战派", 1),
    ("jaredpalmer", "实战派", 1), ("mxstbr", "实战派", 1), ("HamelHusain", "实战派", 1),
    ("trq212", "实战派", 1), ("_catwu", "实战派", 1), ("lydiahallie", "实战派", 1),
    ("pranathiperii", "实战派", 1), ("mitsuhiko", "实战派", 1),
    ("soumithchintala", "大佬", 1), ("addyosmani", "信息源", 1),
    ("thsottiaux", "来源", 1), ("ajambrosino", "来源", 1),
    ("polynoamial", "大佬", 0), ("giffmana", "大佬", 0), ("aidan_mclau", "大佬", 0),
    ("embirico", "实战派", 0), ("badlogicgames", "实战派", 0), ("delba_oliveira", "实战派", 0),
    ("goodside", "信息源", 0), ("mattshumer_", "信息源", 0), ("petergyang", "信息源", 0),
    ("arankomatsuzaki", "信息源", 0), ("theo", "信息源", 0), ("GergelyOrosz", "信息源", 0),
    ("alexeheath", "信息源", 0), ("danshipper", "信息源", 0), ("paulg", "信息源", 0),
    ("OpenAIDevs", "官方", 0), ("AnthropicAI", "官方", 0), ("opencode", "官方", 0),
    ("Codex_Changelog", "官方", 0),
]

_init_lock = threading.Lock()
_refresh_lock = threading.Lock()


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _init_lock:
        conn = db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts(
          screen_name TEXT PRIMARY KEY, category TEXT, track INTEGER DEFAULT 0,
          name TEXT, avatar TEXT, followers INTEGER, last_fetch TEXT, last_error TEXT);
        CREATE TABLE IF NOT EXISTS tweets(
          tweet_id TEXT PRIMARY KEY, screen_name TEXT, text TEXT,
          created_at TEXT, favorites INTEGER, retweets INTEGER,
          replies INTEGER, views INTEGER, media_url TEXT);
        CREATE INDEX IF NOT EXISTS idx_tweets_time ON tweets(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_tweets_user ON tweets(screen_name);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        """)
        for handle, cat, track in SEED:
            conn.execute(
                "INSERT OR IGNORE INTO accounts(screen_name,category,track) VALUES(?,?,?)",
                (handle, cat, track))
        conn.commit()
        conn.close()


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def month_key():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def quota_used():
    conn = db()
    used = int(meta_get(conn, "quota_" + month_key(), "0") or 0)
    conn.close()
    return used


def api_get(endpoint, params):
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"https://{API_HOST}/{endpoint}?{qs}",
        headers={"x-rapidapi-key": API_KEY, "x-rapidapi-host": API_HOST})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.loads(r.read().decode())
    conn = db()
    used = int(meta_get(conn, "quota_" + month_key(), "0") or 0)
    meta_set(conn, "quota_" + month_key(), str(used + 1))
    conn.commit()
    conn.close()
    return body


def parse_time(s):
    # "Sun Aug 02 03:00:09 +0000 2026" -> ISO UTC
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc)\
            .strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return s


def fetch_user(handle, include_profile=True):
    """抓一个账号的推文写库;include_profile=True 时顺带更新资料(多耗 1 次 API)。
    返回 (推文数, None) 或 (0, 错误)。"""
    conn = db()
    if include_profile:
        try:
            prof = api_get("screenname.php", {"screenname": handle})
            if prof.get("status") != "active":
                raise ValueError(prof.get("status") or "empty profile")
            conn.execute(
                "UPDATE accounts SET name=?,avatar=?,followers=?,last_fetch=?,last_error=NULL "
                "WHERE screen_name=?",
                (prof.get("name") or handle, prof.get("avatar"), prof.get("sub_count"),
                 datetime.now(timezone.utc).isoformat(timespec="seconds"), handle))
            conn.commit()
        except Exception as e:
            conn.execute("UPDATE accounts SET last_error=? WHERE screen_name=?",
                         (str(e)[:200], handle))
            conn.commit()
            conn.close()
            return 0, str(e)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    try:
        tl = api_get("timeline.php", {"screenname": handle})
    except Exception as e:
        conn = db()
        conn.execute("UPDATE accounts SET last_error=? WHERE screen_name=?",
                     ("timeline: " + str(e)[:150], handle))
        conn.commit()
        conn.close()
        return 0, str(e)

    tweets = tl.get("timeline") or []
    conn = db()
    n = 0
    for t in tweets:
        media = (t.get("media") or [])
        media_url = ""
        if media and isinstance(media, list):
            media_url = media[0].get("media_url_https") or media[0].get("url") or ""
        conn.execute(
            "INSERT OR IGNORE INTO tweets(tweet_id,screen_name,text,created_at,"
            "favorites,retweets,replies,views,media_url) VALUES(?,?,?,?,?,?,?,?,?)",
            (t.get("tweet_id"), handle, t.get("text") or "",
             parse_time(t.get("created_at") or ""),
             t.get("favorites"), t.get("retweets"), t.get("replies"),
             t.get("views"), media_url))
        n += 1
    conn.commit()
    conn.close()
    return n, None


def refresh(tracked_only=True, handles=None):
    """刷新账号推文。返回 {ok:[], failed:[]}"""
    if not _refresh_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        conn = db()
        if handles:
            rows = conn.execute(
                "SELECT screen_name FROM accounts WHERE screen_name IN (%s)"
                % ",".join("?" * len(handles)), handles).fetchall()
        else:
            rows = conn.execute(
                "SELECT screen_name FROM accounts WHERE track=1" if tracked_only
                else "SELECT screen_name FROM accounts").fetchall()
        conn.close()
        ok, failed = [], []
        for i, row in enumerate(rows):
            h = row["screen_name"]
            n, err = fetch_user(h, include_profile=handles is not None)
            (ok if not err else failed).append({"handle": h, "tweets": n, "error": err})
            time.sleep(1.2)
        meta = db()
        meta_set(meta, "last_refresh", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        meta.commit()
        meta.close()
        return {"ok": ok, "failed": failed, "used": quota_used()}
    finally:
        _refresh_lock.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            self._send(200, "text/html; charset=utf-8", HTML.read_bytes())
        elif u.path == "/api/status":
            conn = db()
            stats = {
                "tracked": conn.execute("SELECT COUNT(*) c FROM accounts WHERE track=1").fetchone()["c"],
                "accounts": conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"],
                "tweets": conn.execute("SELECT COUNT(*) c FROM tweets").fetchone()["c"],
                "last_refresh": meta_get(conn, "last_refresh"),
                "quota_used": quota_used(),
                "quota_limit": QUOTA_HARD_LIMIT,
                "busy": _refresh_lock.locked(),
            }
            conn.close()
            self._json(stats)
        elif u.path == "/api/feed":
            rng = (q.get("range") or ["7d"])[0]
            search = (q.get("q") or [""])[0].strip()
            author = (q.get("author") or [""])[0].strip()
            sort = (q.get("sort") or ["best"])[0]
            quality = (q.get("quality") or ["dry"])[0]
            where, args = [], []
            if rng == "today":
                where.append("t.created_at >= datetime('now','-1 day')")
            elif rng == "3d":
                where.append("t.created_at >= datetime('now','-3 day')")
            elif rng == "7d":
                where.append("t.created_at >= datetime('now','-7 day')")
            elif rng == "30d":
                where.append("t.created_at >= datetime('now','-30 day')")
            if search:
                where.append("(t.text LIKE ? OR t.screen_name LIKE ? OR a.name LIKE ?)")
                args += [f"%{search}%", f"%{search}%", f"%{search}%"]
            if author:
                where.append("t.screen_name = ?")
                args.append(author)
            conn = db()
            rows = conn.execute(
                "SELECT t.*, a.name AS a_name, a.avatar AS a_avatar, a.category AS a_category "
                "FROM tweets t LEFT JOIN accounts a ON a.screen_name = t.screen_name " +
                ("WHERE " + " AND ".join(where) if where else ""), args).fetchall()
            conn.close()

            import math
            feed = []
            for r in rows:
                t = dict(r)
                text = t.get("text") or ""
                m = RE_RT.match(text)
                is_rt = bool(m)
                body_len = len(text) - (m.end() if m else 0)
                eng = (t.get("favorites") or 0) + 2 * (t.get("retweets") or 0) + (t.get("replies") or 0)
                # 价值分:互动热度(对数) + 内容量 + 原创加分,换算到 0~10
                raw = math.log10(1 + eng) * 8 + min(body_len, 600) / 600 * 2 \
                    + (0 if is_rt else 1.5)
                t["score"] = round(min(10, raw / 5), 1)
                t["is_rt"] = is_rt
                t["eng"] = eng
                # 只看干货:转推、低互动短帖直接过滤
                if quality == "dry":
                    if is_rt:
                        continue
                    if eng < 20 and body_len < 80:
                        continue
                feed.append(t)

            if sort == "hot":
                feed.sort(key=lambda t: -(t["eng"] or 0))
            elif sort == "best":
                feed.sort(key=lambda t: -t["score"])
            else:
                feed.sort(key=lambda t: t["created_at"] or "", reverse=True)
            self._json({"tweets": feed[:500]})
        elif u.path == "/api/accounts":
            conn = db()
            rows = conn.execute(
                "SELECT a.*, (SELECT COUNT(*) FROM tweets t WHERE t.screen_name=a.screen_name) n "
                "FROM accounts a ORDER BY a.track DESC, a.category, a.screen_name").fetchall()
            out = [dict(r) for r in rows]
            conn.close()
            self._json({"accounts": out})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = {}
        if length:
            try:
                body = json.loads(self.rfile.read(length).decode() or "{}")
            except Exception:
                body = {}
        if u.path == "/api/refresh":
            if quota_used() >= QUOTA_HARD_LIMIT:
                self._json({"error": "本月免费额度已用完 (1000 次)"}, 429)
                return
            handles = body.get("handles")
            if handles:
                result = refresh(handles=handles)
            else:
                result = refresh(tracked_only=bool(body.get("tracked_only", True)))
            self._json(result)
        elif u.path == "/api/accounts/toggle":
            conn = db()
            conn.execute("UPDATE accounts SET track=? WHERE screen_name=?",
                         (1 if body.get("track") else 0, body.get("screen_name")))
            conn.commit()
            conn.close()
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)


def main():
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"X 监控站运行中: http://127.0.0.1:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
