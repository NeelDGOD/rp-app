import os, re, json, uuid, secrets, asyncio, threading, time, base64, hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
# from huggingface_hub import InferenceClient
from openai import OpenAI
import bcrypt
import httpx
from cryptography.fernet import Fernet

# ── CONFIG ────────────────────────────────────────────────────────────────────
TURSO_URL   = os.environ.get("TURSO_URL", "file:rp.db")
TURSO_TOKEN = os.environ.get("TURSO_TOKEN", "")
DEFAULT_MODEL = "gemini-3.8-flash"
OPENAI_COMPAT_BASE_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "mistral": "https://api.mistral.ai/v1",
    "groq": "https://api.groq.com/openai/v1",
    "navy": "https://api.navy/v1",
    "freetheai": "https://api.freetheai.org/v1",
    "budsai": "https://apichat.budsin.dev/v1",
    "forest": "https://theforestproxy.pages.dev/v1",
    "routmy": "https://api.rout.my/v1",
    "hms": "https://100milionseek.top/v1",
    "numes": "https://api.numes.ai/api/v1",
}
PUTER_URL = "https://api.puter.com/drivers/call"
# A stalled provider (Puter can hang instead of erroring once its allowance is
# spent) must fail fast so the fallback chain can take over.
LLM_TIMEOUT = 60
LLM_MAX_RETRIES = 1
# Puter's free queue can stay silent for 30s+ before the first token, and a full
# memory document takes ~40s when it isn't streamed, so it gets a longer read limit.
PUTER_TIMEOUT = httpx.Timeout(LLM_TIMEOUT, read=120)
# Puter's free route is served by varying upstreams, and only some of them (Alibaba
# Cloud) run an input content inspection that rejects the request. The identical
# request usually passes on a retry, so it's retried before falling back.
MODERATION_ERROR = "DataInspectionFailed"
MODERATION_RETRIES = 2
MAX_CONTEXT   = 20
MEM_INTERVAL  = 6
EMBED_MODEL   = "gemini-embedding-001"
EMBED_DIMS    = 768
RAG_TOP_K     = 3
ADMIN_EMAIL   = "admin@chat.com"
ADMIN_PASSWORD = "admin"
KEYS_SECRET   = os.environ.get("KEYS_SECRET", "")
LOG_RETENTION_DAYS = 14
CLIENT_LOG_MAX_ROWS = 3000
CLIENT_LOG_BATCH = 200
SYNCED_SETTINGS = (
    # "hf_token", "hf_model",
    "openrouter_token", "nvidia_token", "gemini_token", "mistral_token", "groq_token", "navy_token", "puter_token", "freetheai_token", "budsai_token", "forest_token", "routmy_token", "hms_token", "numes_token",
    "openrouter_model", "nvidia_model", "gemini_model", "mistral_model", "groq_model", "navy_model", "puter_model", "freetheai_model", "budsai_model", "forest_model", "routmy_model", "hms_model", "numes_model",
    "llm_provider", "saved_models", "use_fallbacks", "model_chain",
)

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

def ts(): return datetime.utcnow().isoformat()

# ── DATABASE ──────────────────────────────────────────────────────────────────
class _DBConnWrapper:
    # libsql rejects a statement with "Stream already in use" when another request is mid-statement on the same
    # underlying stream. The statement did not run, so asking again a moment later is always safe, on every call
    # (reads and the final commit included), not only the ones a caller remembered to wrap.
    BUSY = "Stream already in use"
    BUSY_TRIES = 6

    def __init__(self, inner):
        self._inner = inner
    def __getattr__(self, name):
        return getattr(self._inner, name)
    def _retry_busy(self, name, *args, **kwargs):
        for attempt in range(self.BUSY_TRIES):
            try:
                return getattr(self._inner, name)(*args, **kwargs)
            except Exception as e:
                if self.BUSY not in str(e) or attempt == self.BUSY_TRIES - 1:
                    raise
                time.sleep(0.25 * (attempt + 1))
    def execute(self, *args, **kwargs):
        return self._retry_busy("execute", *args, **kwargs)
    def executescript(self, *args, **kwargs):
        return self._retry_busy("executescript", *args, **kwargs)
    def commit(self):
        return self._retry_busy("commit")
    def close(self):
        close = getattr(self._inner, "close", None)
        if close:
            close()

def get_db():
    try:
        import libsql_experimental as libsql
        if TURSO_TOKEN:
            conn = libsql.connect(TURSO_URL, auth_token=TURSO_TOKEN)
        else:
            conn = libsql.connect(TURSO_URL)
        return _DBConnWrapper(conn)
    except ImportError:
        import sqlite3
        conn = sqlite3.connect(TURSO_URL.replace("file:", ""))
        conn.row_factory = sqlite3.Row
        return conn

def q(conn, sql, params=()):
    cur = conn.execute(sql, params)
    return cur

# cursor.description is unreliable across libsql_experimental versions (some
# builds return it empty even for successful SELECT *), so column names are
# passed explicitly per table instead of introspected from the cursor.
TABLE_COLS = {
    "users": ["id", "email", "password_hash", "created_at"],
    "sessions": ["token", "user_id", "created_at"],
    "bots": ["id", "name", "content", "created_at", "updated_at", "user_id"],
    "chats": ["id", "name", "bot_id", "created_at", "updated_at", "user_id"],
    "branches": ["id", "chat_id", "parent_branch_id", "fork_message_index",
                 "history", "memory", "turn_counter", "created_at", "updated_at", "director_note"],
    "bookmarks": ["id", "chat_id", "branch_id", "label", "history", "memory",
                  "turn_counter", "created_at"],
    "memory_chunks": ["id", "branch_id", "content", "embedding", "created_at"],
    "ai_chats": ["id", "name", "history", "created_at", "updated_at", "user_id"],
    "user_settings": ["user_id", "data"],
    "api_errors": ["id", "user_id", "created_at", "kind", "provider", "model", "message", "fell_back"],
    "chat_active_branch": ["chat_id", "branch_id"],
    "client_events": ["id", "user_id", "created_at", "device", "kind", "message", "data"],
    "debug_keys": ["key_hash", "user_id", "created_at"],
}

def rows(conn, sql, params=(), cols=None):
    cur = conn.execute(sql, params)
    if cols is None:
        cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

def row(conn, sql, params=(), cols=None):
    r = rows(conn, sql, params, cols)
    return r[0] if r else None

TRANSIENT_DB_ERRORS = ("Stream already in use", "stream not found")

def with_db_retry(fn, attempts=3, delay=0.3):
    """Run a block of database work, retrying on libsql's transient Hrana stream
    errors — 'stream already in use' (concurrent requests racing on the same
    underlying stream) and 'stream not found' (the server dropped it) — instead
    of surfacing them to the user or crashing startup."""
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as e:
            if any(msg in str(e) for msg in TRANSIENT_DB_ERRORS) and attempt < attempts - 1:
                time.sleep(delay * (attempt + 1))
                continue
            raise

SCHEMA = """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bots (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, content TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chats (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, bot_id TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS branches (
            id TEXT PRIMARY KEY, chat_id TEXT NOT NULL,
            parent_branch_id TEXT, fork_message_index INTEGER NOT NULL DEFAULT 0,
            history TEXT NOT NULL DEFAULT '[]', memory TEXT NOT NULL DEFAULT '',
            turn_counter INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            director_note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS bookmarks (
            id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, branch_id TEXT NOT NULL,
            label TEXT NOT NULL, history TEXT NOT NULL, memory TEXT NOT NULL DEFAULT '',
            turn_counter INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS memory_chunks (
            id TEXT PRIMARY KEY, branch_id TEXT NOT NULL,
            content TEXT NOT NULL, embedding TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_chats (
            id TEXT PRIMARY KEY, name TEXT NOT NULL,
            history TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            user_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id TEXT PRIMARY KEY, data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS api_errors (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL,
            kind TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
            message TEXT NOT NULL, fell_back INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_api_errors_user ON api_errors(user_id, created_at);
        CREATE TABLE IF NOT EXISTS chat_active_branch (
            chat_id TEXT PRIMARY KEY, branch_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS client_events (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, device TEXT NOT NULL,
            kind TEXT NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_client_events_user ON client_events(user_id, created_at);
        CREATE TABLE IF NOT EXISTS debug_keys (
            key_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
        );
    """

def init_db():
    conn = get_db()
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    conn.commit()
    conn.close()

def ensure_schema(init=init_db, attempts=8, delay=1.0, what="Schema check") -> bool:
    """Create the tables if they are missing. Turso can refuse requests for a while around a deploy, and a database
    that has been used already has its tables, so a failure here must not stop the server from starting."""
    try:
        with_db_retry(init, attempts=attempts, delay=delay)
        return True
    except Exception as e:
        print(f"{what} failed, starting anyway: {e}", flush=True)
        return False

def retry_schema_in_background(init=init_db, every=30, tries=40):
    def run():
        for _ in range(tries):
            time.sleep(every)
            if ensure_schema(init, attempts=1):
                return
    threading.Thread(target=run, daemon=True).start()

if not ensure_schema():
    retry_schema_in_background()

# ── AUTH ──────────────────────────────────────────────────────────────────────
def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()

def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())

def run_migrations():
    conn = get_db()
    # bots/chats predate per-user ownership — add the column for older deployments.
    # CREATE TABLE IF NOT EXISTS above won't add columns to an already-existing table.
    for stmt in ("ALTER TABLE bots ADD COLUMN user_id TEXT",
                 "ALTER TABLE chats ADD COLUMN user_id TEXT",
                 "ALTER TABLE branches ADD COLUMN director_note TEXT NOT NULL DEFAULT ''"):
        try:
            conn.execute(stmt)
        except Exception:
            pass
    conn.commit()

    admin = row(conn, "SELECT * FROM users WHERE email=?", (ADMIN_EMAIL,), cols=TABLE_COLS["users"])
    if admin:
        admin_id = admin["id"]
    else:
        admin_id = str(uuid.uuid4())
        q(conn, "INSERT INTO users VALUES (?,?,?,?)",
          (admin_id, ADMIN_EMAIL, hash_password(ADMIN_PASSWORD), ts()))
        conn.commit()

    # Any bot/chat created before accounts existed belongs to admin.
    q(conn, "UPDATE bots SET user_id=? WHERE user_id IS NULL OR user_id=''", (admin_id,))
    q(conn, "UPDATE chats SET user_id=? WHERE user_id IS NULL OR user_id=''", (admin_id,))
    conn.commit()
    conn.close()

# Same tolerance as the schema step: a Turso hiccup during a deploy must not crash the server at startup.
if not ensure_schema(run_migrations, what="Migration"):
    retry_schema_in_background(run_migrations)

def require_user(x_auth_token: str = Header(...)) -> str:
    conn = get_db()
    s = row(conn, "SELECT * FROM sessions WHERE token=?", (x_auth_token,), cols=TABLE_COLS["sessions"])
    conn.close()
    if not s:
        raise HTTPException(401, "Invalid or expired session")
    return s["user_id"]

class LoginReq(BaseModel):
    email: str
    password: str

@app.post("/auth/register")
def register(data: LoginReq):
    email = data.email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Invalid email")
    if len(data.password) < 4:
        raise HTTPException(400, "Password must be at least 4 characters")
    conn = get_db()
    existing = row(conn, "SELECT * FROM users WHERE email=?", (email,), cols=TABLE_COLS["users"])
    if existing:
        conn.close()
        raise HTTPException(400, "An account with that email already exists")
    uid = str(uuid.uuid4())
    q(conn, "INSERT INTO users VALUES (?,?,?,?)", (uid, email, hash_password(data.password), ts()))
    token = secrets.token_hex(32)
    q(conn, "INSERT INTO sessions VALUES (?,?,?)", (token, uid, ts()))
    conn.commit(); conn.close()
    return {"token": token, "email": email}

@app.post("/auth/login")
def login(data: LoginReq):
    conn = get_db()
    u = row(conn, "SELECT * FROM users WHERE email=?", (data.email.strip().lower(),), cols=TABLE_COLS["users"])
    if not u or not verify_password(data.password, u["password_hash"]):
        conn.close()
        raise HTTPException(401, "Invalid email or password")
    token = secrets.token_hex(32)
    q(conn, "INSERT INTO sessions VALUES (?,?,?)", (token, u["id"], ts()))
    conn.commit(); conn.close()
    return {"token": token, "email": u["email"]}

@app.post("/auth/logout")
def logout(x_auth_token: str = Header(...)):
    conn = get_db()
    q(conn, "DELETE FROM sessions WHERE token=?", (x_auth_token,))
    conn.commit(); conn.close()
    return {"ok": True}

@app.get("/auth/me")
def me(user_id: str = Depends(require_user)):
    conn = get_db()
    u = row(conn, "SELECT * FROM users WHERE id=?", (user_id,), cols=TABLE_COLS["users"])
    conn.close()
    if not u: raise HTTPException(404)
    return {"email": u["email"]}

# ── SETTINGS (API keys + model choices, stored per account, encrypted at rest) ─
def settings_cipher() -> Fernet:
    if not KEYS_SECRET:
        raise HTTPException(503, "KEYS_SECRET is not configured on the server")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(KEYS_SECRET.encode()).digest()))

class SettingsPayload(BaseModel):
    settings: dict

@app.get("/settings")
def get_settings(user_id: str = Depends(require_user)):
    cipher = settings_cipher()
    conn = get_db()
    r = row(conn, "SELECT * FROM user_settings WHERE user_id=?", (user_id,), cols=TABLE_COLS["user_settings"])
    conn.close()
    return {"settings": json.loads(cipher.decrypt(r["data"].encode())) if r else {}}

@app.put("/settings")
def put_settings(data: SettingsPayload, user_id: str = Depends(require_user)):
    cipher = settings_cipher()
    settings = {k: v for k, v in data.settings.items() if k in SYNCED_SETTINGS and isinstance(v, str) and v}
    conn = get_db()
    q(conn, "INSERT OR REPLACE INTO user_settings VALUES (?,?)", (user_id, cipher.encrypt(json.dumps(settings).encode()).decode()))
    conn.commit(); conn.close()
    return {"ok": True}

@app.get("/health")
def health():
    return {"ok": True}

# ── CLIENT LOG ────────────────────────────────────────────────────────────────
# What the app itself saw: settings changes, every model call from the browser, retries, memory updates, app errors.
# Never chat text, replies or keys: the app does not send them, and anything that looks like one is dropped here too.
SECRET_FIELD = re.compile(r"token|key|secret|password|authorization|content|message|prompt|text", re.IGNORECASE)

def scrub(value, depth=0):
    if isinstance(value, dict):
        return {k: scrub(v, depth + 1) for k, v in value.items() if not SECRET_FIELD.search(str(k))} if depth < 4 else {}
    if isinstance(value, list):
        return [scrub(v, depth + 1) for v in value[:30]] if depth < 4 else []
    if isinstance(value, str):
        return value[:300]
    return value

class ClientEvent(BaseModel):
    t: str = ""
    kind: str
    message: str = ""
    data: dict = {}

class ClientLogBatch(BaseModel):
    device: str = ""
    events: List[ClientEvent]

def event_time(t: str) -> str:
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).replace(tzinfo=None).isoformat()
    except Exception:
        return ts()

@app.post("/client-log")
def post_client_log(batch: ClientLogBatch, user_id: str = Depends(require_user)):
    events = batch.events[:CLIENT_LOG_BATCH]
    rows_ = []
    for e in events:
        data = json.dumps(scrub(e.data))
        rows_.append((str(uuid.uuid4()), user_id, event_time(e.t), batch.device[:80], e.kind[:40], e.message[:300],
                      data if len(data) <= 2000 else json.dumps({"truncated": True})))
    cutoff = (datetime.utcnow() - timedelta(days=LOG_RETENTION_DAYS)).isoformat()

    # The database is a network hop away, so every statement costs a round trip: the whole batch is one INSERT and the
    # clean-up one DELETE, instead of a statement per event.
    def _store():
        conn = get_db()
        for start in range(0, len(rows_), 50):
            chunk = rows_[start:start + 50]
            q(conn, "INSERT INTO client_events VALUES " + ",".join(["(?,?,?,?,?,?,?)"] * len(chunk)), tuple(v for row in chunk for v in row))
        q(conn, "DELETE FROM client_events WHERE user_id=? AND (created_at < ? OR id NOT IN "
                "(SELECT id FROM client_events WHERE user_id=? ORDER BY created_at DESC LIMIT ?))", (user_id, cutoff, user_id, CLIENT_LOG_MAX_ROWS))
        conn.commit(); conn.close()
    if not rows_:
        return {"stored": 0}
    with_db_retry(_store)
    return {"stored": len(events)}

def read_client_events(user_id: str, limit: int) -> list:
    conn = get_db()
    r = rows(conn, "SELECT created_at, device, kind, message, data FROM client_events WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
             (user_id, max(1, min(limit, 1000))), cols=["created_at", "device", "kind", "message", "data"])
    conn.close()
    for e in r:
        e["data"] = json.loads(e["data"])
    return r

@app.get("/client-log")
def get_client_log(limit: int = 300, user_id: str = Depends(require_user)):
    return {"events": read_client_events(user_id, limit)}

@app.delete("/client-log")
def clear_client_log(user_id: str = Depends(require_user)):
    db_write("DELETE FROM client_events WHERE user_id=?", (user_id,))
    return {"ok": True}

# A debug key lets someone you give it to read this log and a summary of your settings (no keys, no chat text), nothing else.
def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()

@app.post("/debug-key")
def create_debug_key(user_id: str = Depends(require_user)):
    key = secrets.token_urlsafe(32)
    db_write("INSERT OR REPLACE INTO debug_keys VALUES (?,?,?)", (key_hash(key), user_id, ts()))
    return {"key": key}

@app.get("/debug-key")
def debug_key_status(user_id: str = Depends(require_user)):
    conn = get_db()
    r = row(conn, "SELECT created_at FROM debug_keys WHERE user_id=?", (user_id,), cols=["created_at"])
    conn.close()
    return {"active": bool(r), "created_at": r["created_at"] if r else None}

@app.delete("/debug-key")
def revoke_debug_key(user_id: str = Depends(require_user)):
    db_write("DELETE FROM debug_keys WHERE user_id=?", (user_id,))
    return {"ok": True}

SETTINGS_SHOWN = ("model_chain", "use_fallbacks", "llm_provider")

def settings_summary(user_id: str) -> dict:
    conn = get_db()
    r = row(conn, "SELECT * FROM user_settings WHERE user_id=?", (user_id,), cols=TABLE_COLS["user_settings"])
    conn.close()
    if not r:
        return {"keys_set": [], "settings": {}}
    saved = json.loads(settings_cipher().decrypt(r["data"].encode()))
    shown = {k: v for k, v in saved.items() if k in SETTINGS_SHOWN or k.endswith("_model")}
    if "model_chain" in shown:
        try:
            shown["model_chain"] = json.loads(shown["model_chain"])
        except Exception:
            pass
    return {"keys_set": sorted(k.replace("_token", "") for k, v in saved.items() if k.endswith("_token") and v), "settings": shown}

@app.get("/debug/{key}")
def read_debug(key: str, limit: int = 400):
    conn = get_db()
    r = row(conn, "SELECT user_id FROM debug_keys WHERE key_hash=?", (key_hash(key),), cols=["user_id"])
    if not r:
        conn.close()
        raise HTTPException(404, "Unknown or revoked debug key")
    user_id = r["user_id"]
    server_errors = rows(conn, "SELECT created_at, kind, provider, model, message, fell_back FROM api_errors WHERE user_id=? ORDER BY created_at DESC LIMIT 100",
                         (user_id,), cols=["created_at", "kind", "provider", "model", "message", "fell_back"])
    conn.close()
    return {"generated_at": ts(), **settings_summary(user_id), "events": read_client_events(user_id, limit), "server_errors": server_errors}

# ── ERROR LOG ─────────────────────────────────────────────────────────────────
@app.get("/logs")
def get_logs(user_id: str = Depends(require_user)):
    conn = get_db()
    r = rows(conn, "SELECT * FROM api_errors WHERE user_id=? ORDER BY created_at DESC LIMIT 100", (user_id,), cols=TABLE_COLS["api_errors"])
    conn.close()
    return [{k: v for k, v in e.items() if k != "user_id"} for e in r]

@app.delete("/logs")
def clear_logs(user_id: str = Depends(require_user)):
    db_write("DELETE FROM api_errors WHERE user_id=?", (user_id,))
    return {"ok": True}

# ── MODELS ────────────────────────────────────────────────────────────────────
class BotCreate(BaseModel):
    name: str; content: str

class BotUpdate(BaseModel):
    name: Optional[str] = None; content: Optional[str] = None

class ChatCreate(BaseModel):
    name: str; bot_id: str

class Rename(BaseModel):
    name: str

class SendMsg(BaseModel):
    content: str; branch_id: str; is_first_turn: bool = False
    reply: Optional[str] = None; served_by: str = ""

class RetryMsg(BaseModel):
    branch_id: str; hint: str = ""
    reply: Optional[str] = None; served_by: str = ""

class BookmarkCreate(BaseModel):
    branch_id: str; label: str

class MemoryCommit(BaseModel):
    reply: Optional[str] = None

class RestoreHistory(BaseModel):
    history: list; memory: str = ""; turn_counter: int = 0

class AIChatCreate(BaseModel):
    name: str = "New Chat"

class AIChatSendMsg(BaseModel):
    content: str
    images: list = []  # data URLs (base64), optional
    reply: Optional[str] = None

# ── SYSTEM PROMPT ─────────────────────────────────────────────────────────────
CMD_RULES = """
COMMAND OVERRIDE RULE:
Anything inside {curly brackets} is a DIRECT COMMAND. You MUST follow it exactly.
- {short}            = 2-3 sentences only, reactive and punchy
- {long}             = full immersive scene, 3-5 paragraphs
- {continue}         = continue scene forward without waiting for user
- {narrator} [text]  = one third-person narrative transition paragraph only
- {as [description]} = adopt described tone/persona for this reply only

Always write detailed immersive roleplay.
Describe body language, tone, emotional shifts.
Use inner italic thoughts naturally.
Only output immersive roleplay text.
"""

PARENTHESES = re.compile(r"\(([^()]{2,})\)")

def ooc_direction(text: str) -> Optional[dict]:
    """Text in (parentheses) is a direction to the writer, the usual roleplay habit for "out of character". It is not
    something the user's character says, so the model is told to carry it out as narration in asterisks instead of
    answering it as the character."""
    directions = [d.strip() for d in PARENTHESES.findall(text or "") if d.strip()]
    if not directions:
        return None
    quoted = " | ".join(f'"{d}"' for d in directions)
    return {"role": "system", "content": (
        "OUT-OF-CHARACTER DIRECTION\n"
        "In the user's latest message, the text inside (parentheses) is a direction to you, the writer. It is not something the "
        "user's character says and it is not addressed to your character. Carry it out as third-person narration written in "
        "*asterisks*, for example *She leans against the counter, drumming her fingers.* Do not answer it as the character "
        "speaking in the first person, and do not mention the parentheses or this note. "
        f"Direction: {quoted}\n"
        "If the message also has text outside the parentheses, respond to that normally, in character, as well.")}

def sys_msg(bot_content: str) -> dict:
    return {"role": "system", "content": f"{bot_content}\n\n{CMD_RULES}"}

AI_CHAT_SYSTEM_PROMPT = "You are a helpful, knowledgeable assistant. Answer directly and naturally, with no persona or roleplay."

def ai_msg_content(text: str, images: list):
    if not images:
        return text
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    for img in images:
        parts.append({"type": "image_url", "image_url": {"url": img}})
    return parts

# ── MEMORY ────────────────────────────────────────────────────────────────────
def mem_field(memory: str, field: str) -> str:
    if not memory: return ""
    m = re.search(rf"{field}:\s*\n(.*?)(?=\n[A-Z &]+:|$)", memory, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""

def resume_injection(memory: str) -> Optional[dict]:
    scene = mem_field(memory, "CURRENT SCENE")
    mood  = mem_field(memory, "EMOTIONAL STATE")
    if not scene and not mood: return None
    parts = ["You are resuming this roleplay session."]
    if scene: parts.append(f"Last scene: {scene}")
    if mood:  parts.append(f"Your current emotional state: {mood}")
    parts.append("Pick up naturally from where things left off.")
    return {"role": "system", "content": "\n".join(parts)}

def build_send_history(history: list, memory: str, resume: Optional[dict] = None) -> list:
    # Stored messages carry extra fields (e.g. "model") that strict providers reject.
    send = [{"role": m["role"], "content": m["content"]} for m in [history[0]] + history[-MAX_CONTEXT:]]
    i = 1
    if memory:
        send.insert(i, {"role": "system", "content": f"RP MEMORY:\n{memory}"}); i += 1
    if resume:
        send.insert(i, resume)
    return send

class PuterClient:
    """Exposes the slice of the OpenAI client the app uses (chat.completions.create)
    over Puter's driver endpoint. Puter's OpenAI-compatible address demands a paid
    subscription, while the route Puter.js itself uses accepts the same free token."""
    def __init__(self, token: str):
        self._token = token
        self.chat = SimpleNamespace(completions=self)

    def create(self, model: str, messages: list, stream: bool = False):
        body = json.dumps({"interface": "puter-chat-completion", "driver": "ai-chat", "test_mode": False,
                           "method": "complete", "args": {"messages": messages, "model": model, "stream": stream},
                           "auth_token": self._token})
        headers = {"Content-Type": "text/plain;actually=json"}
        if stream:
            return self._stream(body, headers)
        r = httpx.post(PUTER_URL, content=body, headers=headers, timeout=PUTER_TIMEOUT)
        self._check(r)
        content = r.json()["result"]["message"]["content"]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    def _stream(self, body: str, headers: dict):
        with httpx.stream("POST", PUTER_URL, content=body, headers=headers, timeout=PUTER_TIMEOUT) as r:
            if r.status_code != 200:
                r.read()
                self._check(r)
            for line in r.iter_lines():
                part = json.loads(line) if line else {}
                if part.get("type") == "text":
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part["text"]))])

    @staticmethod
    def _check(r):
        if r.status_code != 200:
            try:
                body = r.json()
                message = body["message"]
                reasons = "; ".join(a.get("upstreamMessage") or a.get("error", "") for a in body.get("attempts", []))
                if reasons:
                    message += f" ({reasons})"
            except Exception:
                message = r.text[:200]
            raise RuntimeError(f"Puter error {r.status_code}: {message}")

def get_client(provider: str, token: str, model: str):
    """Return (chat client, model id) for the requested provider. Every provider
    in OPENAI_COMPAT_BASE_URLS takes the model id as-is via its OpenAI-compatible API."""
    if provider == "puter":
        return PuterClient(token.strip()), model
    # A pasted key often carries a trailing space/newline, which the HTTP layer
    # rejects and the OpenAI client reports only as a bare "Connection error.".
    return OpenAI(api_key=token.strip(), base_url=OPENAI_COMPAT_BASE_URLS[provider],
                  timeout=LLM_TIMEOUT, max_retries=LLM_MAX_RETRIES), model
    # Hugging Face (disabled: free accounts no longer get Inference Providers credits).
    # "huggingface" expects a "repo_id:provider" model string as copied from HF's model page.
    # if ":" in model:
    #     repo_id, hf_provider = model.split(":", 1)
    # else:
    #     repo_id, hf_provider = model, "auto"
    # return InferenceClient(provider=hf_provider, api_key=token), repo_id

def llm_candidates(x_hf_token: str = Header(...), x_model: str = Header(default=DEFAULT_MODEL),
                   x_provider: str = Header(default="gemini"), x_fallbacks: str = Header(default="[]")) -> list:
    """The selected (provider, token, model) followed by the user's fallbacks, in order."""
    return [(x_provider, x_hf_token, x_model)] + [(f["provider"], f["token"], f["model"]) for f in json.loads(x_fallbacks)]

def bot_check(e: Exception) -> bool:
    """True when a provider answered with Cloudflare's bot-check page instead of a reply."""
    message = str(e).lower()
    return ("<html" in message or "<!doctype" in message) and ("just a moment" in message or "challenges.cloudflare.com" in message)

# A bot check can be intermittent, so it is retried a couple of times, like a moderation rejection; if it persists,
# the source's other models are skipped (they sit behind the same check) and the next source is tried.
def capacity_busy(e: Exception) -> bool:
    """Numes' free route answers 429 "provider capacity is exhausted" when its upstream is full; it usually clears within seconds."""
    return "provider capacity is exhausted" in str(e).lower()

def retryable(e: Exception) -> bool:
    return MODERATION_ERROR in str(e) or bot_check(e) or capacity_busy(e)

def pause_before_retry(e: Exception):
    if bot_check(e) or capacity_busy(e):
        time.sleep(2)

# Some sources are called from the user's browser, because they refuse requests from this server. For those, every
# model-calling endpoint has two extra steps, chosen with the x-phase header: "prepare" returns the exact messages the
# model should receive and saves nothing; "commit" saves a reply the browser already fetched, exactly as if this
# server had streamed it. Without the header nothing changes.
def reply_text(reply: Optional[str]) -> str:
    if not isinstance(reply, str) or not reply.strip():
        raise HTTPException(400, "Empty reply")
    return reply

def error_text(e: Exception) -> str:
    """A provider that answers with a web page (a Cloudflare bot check, a gateway error) must not put that page into
    the chat toast or the error log; say what happened instead, keeping the HTTP status when there is one."""
    message = str(e)
    lowered = message.lower()
    if "<html" not in lowered and "<!doctype" not in lowered:
        return message
    status = re.search(r"(?<!\d)([1-5]\d\d)(?!\d)", message[:60])
    why = "the provider's bot check (Cloudflare) blocked this server instead of answering" if bot_check(e) else "the provider returned a web page instead of an answer"
    return why + (f" (HTTP {status.group(1)})" if status else "")

def log_api_error(user_id: str, kind: str, provider: str, model: str, error: Exception,
                  secret: str = "", fell_back: bool = False):
    """Record a failed provider call in the database. Logging must never break the
    request it describes, so any failure here is swallowed."""
    message = error_text(error)
    if secret.strip():
        message = message.replace(secret.strip(), "[key]")
    cutoff = (datetime.utcnow() - timedelta(days=LOG_RETENTION_DAYS)).isoformat()
    try:
        db_write("INSERT INTO api_errors VALUES (?,?,?,?,?,?,?,?)",
                 (str(uuid.uuid4()), user_id, ts(), kind, provider, model, message[:500], int(fell_back)))
        db_write("DELETE FROM api_errors WHERE created_at < ?", (cutoff,))
    except Exception:
        pass

def complete(llm: list, messages: list, user_id: str) -> str:
    blocked, failure = set(), None
    for i, (provider, token, model) in enumerate(llm):
        if provider in blocked:
            continue
        client, model_id = get_client(provider, token, model)
        for attempt in range(1 + MODERATION_RETRIES):
            try:
                content = client.chat.completions.create(model=model_id, messages=messages).choices[0].message.content
                if not content or not content.strip():
                    raise RuntimeError(f"{provider} returned an empty reply (a reasoning model can spend its whole token allowance thinking)")
                return content
            except Exception as e:
                failure = e
                retry = attempt < MODERATION_RETRIES and retryable(e)
                log_api_error(user_id, "memory", provider, model, e, token, fell_back=retry or i < len(llm) - 1)
                if retry:
                    pause_before_retry(e)
                    continue
                if bot_check(e):
                    blocked.add(provider)
                break
    raise failure

# Provider SDKs iterate the stream synchronously (blocking network I/O per chunk).
# Running that directly inside an `async def` route blocks the whole event loop,
# freezing every other request until the provider responds. Running the iteration
# on a worker thread and relaying chunks through a queue keeps a slow/stuck
# provider from stalling anything but its own request.
class _KeepAlive:
    pass

KEEPALIVE = _KeepAlive()
KEEPALIVE_INTERVAL = 15  # seconds of silence tolerated before emitting a heartbeat

class LLMStream:
    """Async-iterable chunk stream; `model` names the candidate that served it."""
    model = ""

    def __init__(self):
        self.gen = None

    def __aiter__(self):
        return self.gen

def stream_chat(llm: list, messages: list, user_id: str):
    result = LLMStream()
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_event_loop()
    done = object()

    def worker():
        try:
            blocked, failure = set(), None
            for i, (provider, token, model) in enumerate(llm):
                if provider in blocked:
                    continue
                client, model_id = get_client(provider, token, model)
                started = False
                for attempt in range(1 + MODERATION_RETRIES):
                    try:
                        for chunk in client.chat.completions.create(model=model_id, messages=messages, stream=True):
                            if chunk.choices and chunk.choices[0].delta.content:
                                started = True
                                result.model = f"{provider} / {model}"
                            loop.call_soon_threadsafe(queue.put_nowait, chunk)
                        return
                    except Exception as e:
                        # Once text has reached the user, switching models would splice
                        # two different replies together, so only fall back before that.
                        failure = e
                        retry = not started and attempt < MODERATION_RETRIES and retryable(e)
                        log_api_error(user_id, "chat", provider, model, e, token, fell_back=retry or not (started or i == len(llm) - 1))
                        if retry:
                            pause_before_retry(e)
                            continue
                        if started:
                            raise
                        if bot_check(e):
                            blocked.add(provider)
                        break
            raise failure
        except Exception as e:
            loop.call_soon_threadsafe(queue.put_nowait, e)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, done)

    threading.Thread(target=worker, daemon=True).start()

    # Render sits behind a proxy that drops connections that go quiet for too
    # long. A slow-to-start provider (cold model, etc.) could otherwise leave
    # the response with zero bytes sent for minutes, so a heartbeat is emitted
    # on the queue timeout to keep the connection alive until real data shows up.
    async def gen():
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_INTERVAL)
            except asyncio.TimeoutError:
                yield KEEPALIVE
                continue
            if item is done:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    result.gen = gen()
    return result

def memory_prompt(history: list, current_memory: str, director_note: str = "") -> list:
    text = "\n".join(
        f"{'User' if m['role']=='user' else 'Bot'}: {m['content']}"
        for m in history[-20:] if m["role"] in ("user", "assistant")
    )
    directive_block = ""
    if director_note:
        directive_block = f"""

ACTIVE DIRECTOR NOTE (an out-of-character instruction currently overriding the character's default behavior): "{director_note}"
Judge from the NEW CONVERSATION whether this note still applies to the current scene, or whether the moment it
was about has clearly passed. After the memory document, add exactly one final line, nothing after it:
DIRECTOR_NOTE: KEEP
or
DIRECTOR_NOTE: DROP"""

    prompt = [
        {"role": "system", "content": f"""Maintain a persistent memory document for an ongoing roleplay.
Given EXISTING memory + NEW conversation, return a fully UPDATED memory document.
NEVER remove old info. Only add or update. Output ONLY the memory document in this structure:

CHARACTERS:
RELATIONSHIP:
KEY EVENTS:
PROMISES & SECRETS:
PHYSICAL STATE:
CURRENT SCENE:
EMOTIONAL STATE:

PHYSICAL STATE records, for every character, what they are wearing, any injuries or physical conditions, where they are,
and anything they are holding or carrying. Keep these facts verbatim as written in the conversation (exact garments,
colors, items); only change them when the conversation changes them, and carry the unchanged ones forward every time.{directive_block}"""},
        {"role": "user", "content": f"EXISTING MEMORY:\n{current_memory or '(none yet)'}\n\nNEW CONVERSATION:\n{text}\n\nReturn the fully updated memory document."}
    ]
    return prompt

def parse_memory_reply(raw: str, director_note: str) -> tuple:
    new_note = director_note
    m = re.search(r"DIRECTOR_NOTE:\s*(KEEP|DROP)", raw, re.IGNORECASE)
    if m:
        raw = raw[:m.start()].rstrip()
        if m.group(1).upper() == "DROP":
            new_note = ""
    return raw, new_note

def do_memory_update(history: list, current_memory: str, llm: list, user_id: str, director_note: str = "") -> tuple:
    raw = complete(llm, memory_prompt(history, current_memory, director_note), user_id)
    return parse_memory_reply(raw, director_note)

# ── RAG (memory chunk embedding + retrieval) ─────────────────────────────────
# Embeddings are computed remotely via Gemini's API rather than loading
# sentence-transformers/torch in-process — that combo's memory footprint was
# what kept OOM-killing the server on free-tier hosts.
def embed_text(text: str, token: str, task: str) -> list:
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{EMBED_MODEL}:embedContent",
        headers={"x-goog-api-key": token.strip()},
        json={"content": {"parts": [{"text": text}]}, "taskType": task, "outputDimensionality": EMBED_DIMS},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["embedding"]["values"]

def cosine_similarity(a: list, b: list) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)

def store_memory_chunk(branch_id: str, content: str, token: str):
    conn = get_db()
    q(conn, "INSERT INTO memory_chunks VALUES (?,?,?,?,?)",
      (str(uuid.uuid4()), branch_id, content, json.dumps(embed_text(content, token, "RETRIEVAL_DOCUMENT")), ts()))
    conn.commit(); conn.close()

def retrieve_relevant_chunks(branch_id: str, query: str, token: str, k: int = RAG_TOP_K) -> list:
    conn = get_db()
    chunks = rows(conn, "SELECT content, embedding FROM memory_chunks WHERE branch_id=?", (branch_id,), cols=["content", "embedding"])
    conn.close()
    if not chunks:
        return []
    query_vec = embed_text(query, token, "RETRIEVAL_QUERY")
    # Chunks stored by the earlier HF bge-small model have a different vector
    # length and can't be compared against Gemini vectors, so they're skipped.
    scored = [(cosine_similarity(query_vec, vec), c["content"])
              for c in chunks if len(vec := json.loads(c["embedding"])) == len(query_vec)]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [content for _, content in scored[:k]]

# ── HELPERS ───────────────────────────────────────────────────────────────────
def get_branch_data(branch_id: str) -> dict:
    conn = get_db()
    b = row(conn, "SELECT * FROM branches WHERE id=?", (branch_id,), cols=TABLE_COLS["branches"])
    conn.close()
    if not b: raise HTTPException(404, "Branch not found")
    b["history"] = json.loads(b["history"])
    if not b["history"]:
        b["history"] = []
    return b

def db_write(sql: str, params: tuple = ()):
    def _do():
        conn = get_db()
        q(conn, sql, params)
        conn.commit(); conn.close()
    with_db_retry(_do)

def touch_chat(chat_id: str):
    db_write("UPDATE chats SET updated_at=? WHERE id=?", (ts(), chat_id))

def save_branch(branch_id: str, history: list, memory: str, turns: int, director_note: str):
    db_write("UPDATE branches SET history=?,memory=?,turn_counter=?,director_note=?,updated_at=? WHERE id=?",
             (json.dumps(history), memory, turns, director_note, ts(), branch_id))

# A branch is saved as one row, and several requests can touch it at once (a memory update
# that takes a minute, new messages, undo). Every read-modify-write on a branch happens under
# its lock and re-reads the row first, so a slow request can never write back a stale copy and
# erase what other requests saved in the meantime. One uvicorn worker, so a process lock suffices.
_branch_locks: dict = {}
_branch_locks_guard = threading.Lock()

def branch_lock(branch_id: str) -> threading.Lock:
    with _branch_locks_guard:
        return _branch_locks.setdefault(branch_id, threading.Lock())

def commit_turn(branch_id: str, system_msg: dict, turn_msgs: list, director_note: Optional[str] = None) -> int:
    """Append one finished turn to the branch's current saved state; returns the new turn counter.
    director_note=None keeps whatever is saved (only a {direct:}/{normal} command in this very
    message may change it)."""
    with branch_lock(branch_id):
        fresh = get_branch_data(branch_id)
        history = fresh["history"]
        if history:
            history[0] = system_msg
        else:
            history = [system_msg]
        turns = fresh["turn_counter"] + 1
        save_branch(branch_id, history + turn_msgs, fresh["memory"], turns,
                    fresh["director_note"] if director_note is None else director_note)
    return turns

def set_active_branch(chat_id: str, branch_id: str):
    """Remember which version of a chat the user was last on, so reopening it lands there."""
    db_write("INSERT OR REPLACE INTO chat_active_branch VALUES (?,?)", (chat_id, branch_id))

def save_memory(branch_id: str, memory: str, director_note: str):
    """Memory updates own only these two columns; history, turn counter and updated_at stay as they are."""
    db_write("UPDATE branches SET memory=?,director_note=? WHERE id=?", (memory, director_note, branch_id))

def get_bot(bot_id: str, conn=None, user_id: str = None) -> dict:
    close = conn is None
    if close: conn = get_db()
    b = row(conn, "SELECT * FROM bots WHERE id=?", (bot_id,), cols=TABLE_COLS["bots"])
    if close: conn.close()
    if not b or (user_id is not None and b["user_id"] != user_id):
        raise HTTPException(404, "Bot not found")
    return b

def chat_owned(chat_id: str, user_id: str, conn=None) -> dict:
    close = conn is None
    if close: conn = get_db()
    c = row(conn, "SELECT * FROM chats WHERE id=?", (chat_id,), cols=TABLE_COLS["chats"])
    if close: conn.close()
    if not c or c["user_id"] != user_id:
        raise HTTPException(404, "Chat not found")
    return c

def branch_owned(branch_id: str, user_id: str) -> dict:
    conn = get_db()
    b = row(conn, "SELECT * FROM branches WHERE id=?", (branch_id,), cols=TABLE_COLS["branches"])
    conn.close()
    if not b: raise HTTPException(404, "Branch not found")
    chat_owned(b["chat_id"], user_id)
    return b

def bookmark_owned(bookmark_id: str, user_id: str) -> dict:
    conn = get_db()
    bm = row(conn, "SELECT * FROM bookmarks WHERE id=?", (bookmark_id,), cols=TABLE_COLS["bookmarks"])
    conn.close()
    if not bm: raise HTTPException(404, "Bookmark not found")
    chat_owned(bm["chat_id"], user_id)
    return bm

def ai_chat_owned(chat_id: str, user_id: str, conn=None) -> dict:
    close = conn is None
    if close: conn = get_db()
    c = row(conn, "SELECT * FROM ai_chats WHERE id=?", (chat_id,), cols=TABLE_COLS["ai_chats"])
    if close: conn.close()
    if not c or c["user_id"] != user_id:
        raise HTTPException(404, "Chat not found")
    return c

# ── BOTS ──────────────────────────────────────────────────────────────────────
@app.get("/bots")
def list_bots(user_id: str = Depends(require_user)):
    conn = get_db()
    r = rows(conn, "SELECT * FROM bots WHERE user_id=? ORDER BY name", (user_id,), cols=TABLE_COLS["bots"])
    conn.close(); return r

@app.post("/bots")
def create_bot(data: BotCreate, user_id: str = Depends(require_user)):
    conn = get_db(); bid = str(uuid.uuid4()); n = ts()
    q(conn, "INSERT INTO bots VALUES (?,?,?,?,?,?)", (bid, data.name, data.content, n, n, user_id))
    conn.commit(); conn.close()
    return {"id": bid, "name": data.name, "content": data.content, "created_at": n, "updated_at": n}

@app.put("/bots/{bot_id}")
def update_bot(bot_id: str, data: BotUpdate, user_id: str = Depends(require_user)):
    conn = get_db(); b = get_bot(bot_id, conn, user_id)
    name = data.name or b["name"]; content = data.content or b["content"]
    q(conn, "UPDATE bots SET name=?,content=?,updated_at=? WHERE id=?", (name, content, ts(), bot_id))
    conn.commit(); conn.close()
    return {"id": bot_id, "name": name, "content": content}

@app.delete("/bots/{bot_id}")
def delete_bot(bot_id: str, user_id: str = Depends(require_user)):
    conn = get_db(); get_bot(bot_id, conn, user_id)
    q(conn, "DELETE FROM bots WHERE id=?", (bot_id,)); conn.commit(); conn.close(); return {"ok": True}

# ── CHATS ─────────────────────────────────────────────────────────────────────
@app.get("/chats")
def list_chats(user_id: str = Depends(require_user)):
    conn = get_db()
    r = rows(conn, "SELECT * FROM chats WHERE user_id=? ORDER BY updated_at DESC", (user_id,), cols=TABLE_COLS["chats"])
    conn.close(); return r

@app.post("/chats")
def create_chat(data: ChatCreate, user_id: str = Depends(require_user)):
    cid = str(uuid.uuid4()); bid = str(uuid.uuid4()); n = ts()

    def _create():
        conn = get_db()
        bot = get_bot(data.bot_id, conn, user_id)
        init_hist = json.dumps([sys_msg(bot["content"])])
        q(conn, "INSERT INTO chats VALUES (?,?,?,?,?,?)", (cid, data.name, data.bot_id, n, n, user_id))
        q(conn, "INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?,?)", (bid, cid, "", 0, init_hist, "", 0, n, n, ""))
        conn.commit(); conn.close()
    with_db_retry(_create)
    return {"id": cid, "name": data.name, "bot_id": data.bot_id, "root_branch_id": bid, "created_at": n}

@app.get("/chats/{chat_id}")
def get_chat(chat_id: str, user_id: str = Depends(require_user)):
    conn = get_db()
    c = chat_owned(chat_id, user_id, conn)
    bs = rows(conn, "SELECT * FROM branches WHERE chat_id=? ORDER BY created_at", (chat_id,), cols=TABLE_COLS["branches"])
    active = row(conn, "SELECT * FROM chat_active_branch WHERE chat_id=?", (chat_id,), cols=TABLE_COLS["chat_active_branch"])
    conn.close()
    for b in bs: b["history"] = json.loads(b["history"])
    c["branches"] = bs
    c["active_branch_id"] = active["branch_id"] if active and any(b["id"] == active["branch_id"] for b in bs) else None
    return c

class ActiveBranch(BaseModel):
    branch_id: str

@app.put("/chats/{chat_id}/active-branch")
def put_active_branch(chat_id: str, data: ActiveBranch, user_id: str = Depends(require_user)):
    conn = get_db()
    chat_owned(chat_id, user_id, conn)
    b = row(conn, "SELECT id FROM branches WHERE id=? AND chat_id=?", (data.branch_id, chat_id), cols=["id"])
    conn.close()
    if not b:
        raise HTTPException(404, "Branch not found")
    set_active_branch(chat_id, data.branch_id)
    return {"ok": True}

@app.put("/chats/{chat_id}/rename")
def rename_chat(chat_id: str, data: Rename, user_id: str = Depends(require_user)):
    conn = get_db(); chat_owned(chat_id, user_id, conn)
    q(conn, "UPDATE chats SET name=?,updated_at=? WHERE id=?", (data.name, ts(), chat_id))
    conn.commit(); conn.close(); return {"ok": True}

@app.delete("/chats/{chat_id}")
def delete_chat(chat_id: str, user_id: str = Depends(require_user)):
    conn = get_db(); chat_owned(chat_id, user_id, conn)
    for tbl in ("bookmarks", "branches", "chat_active_branch", "chats"):
        q(conn, f"DELETE FROM {tbl} WHERE {'chat_id' if tbl!='chats' else 'id'}=?", (chat_id,))
    conn.commit(); conn.close(); return {"ok": True}

@app.post("/chats/{chat_id}/clone")
def clone_chat(chat_id: str, data: Rename, user_id: str = Depends(require_user)):
    conn = get_db()
    c = chat_owned(chat_id, user_id, conn)
    bs = rows(conn, "SELECT * FROM branches WHERE chat_id=?", (chat_id,), cols=TABLE_COLS["branches"])
    new_cid = str(uuid.uuid4()); n = ts()
    id_map = {b["id"]: str(uuid.uuid4()) for b in bs}
    q(conn, "INSERT INTO chats VALUES (?,?,?,?,?,?)", (new_cid, data.name, c["bot_id"], n, n, user_id))
    for b in bs:
        np = id_map.get(b["parent_branch_id"]) if b["parent_branch_id"] else ""
        q(conn, "INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?,?)",
          (id_map[b["id"]], new_cid, np, b["fork_message_index"], b["history"], b["memory"], b["turn_counter"], n, n, b["director_note"]))
    old_active = row(conn, "SELECT * FROM chat_active_branch WHERE chat_id=?", (chat_id,), cols=TABLE_COLS["chat_active_branch"])
    if old_active and old_active["branch_id"] in id_map:
        q(conn, "INSERT OR REPLACE INTO chat_active_branch VALUES (?,?)", (new_cid, id_map[old_active["branch_id"]]))
    conn.commit(); conn.close()
    return {"id": new_cid, "name": data.name}

# ── SEND (STREAMING) ──────────────────────────────────────────────────────────
@app.post("/chats/{chat_id}/send")
async def send_message(chat_id: str, data: SendMsg,
                       llm: list = Depends(llm_candidates),
                       x_use_rag: str = Header(default="false"),
                       x_embed_token: str = Header(default=""),
                       x_phase: str = Header(default=""),
                       user_id: str = Depends(require_user)):
    conn = get_db()
    c = chat_owned(chat_id, user_id, conn)
    bot = get_bot(c["bot_id"], conn); conn.close()

    b = get_branch_data(data.branch_id)

    # Guard against empty history
    if not b["history"]:
        b["history"] = [sys_msg(bot["content"])]
    else:
        b["history"][0] = sys_msg(bot["content"])

    note_before = b["director_note"]

    cmds = re.findall(r"{([^}]+)}", data.content)
    cleaned = re.sub(r"{[^}]+}", "", data.content).strip()

    # {direct: ...} sets a sticky director note that stays in effect (re-injected every
    # turn) until replaced or cleared with {normal}/{reset} — unlike the other one-shot
    # commands below, which only apply to this single message.
    oneshot_cmds = []
    for c in cmds:
        stripped = c.strip()
        m = re.match(r"direct:\s*(.+)", stripped, re.IGNORECASE)
        if m:
            b["director_note"] = m.group(1).strip()
        elif stripped.lower() in ("normal", "reset"):
            b["director_note"] = ""
        else:
            oneshot_cmds.append(stripped)

    resume = resume_injection(b["memory"]) if data.is_first_turn else None
    send_hist = build_send_history(b["history"], b["memory"], resume)

    if x_phase != "commit" and x_use_rag.lower() == "true" and x_embed_token:
        # RAG context is a best-effort enhancement — a broken/unauthorized
        # embed token must never block sending the actual chat message.
        try:
            relevant = retrieve_relevant_chunks(data.branch_id, cleaned, x_embed_token)
            if relevant:
                send_hist.append({"role": "system", "content": "RELEVANT PAST MEMORY:\n" + "\n---\n".join(relevant)})
        except Exception as e:
            log_api_error(user_id, "embedding", "gemini", EMBED_MODEL, e, x_embed_token)

    if b["director_note"]:
        send_hist.append({"role": "system", "content": f"ONGOING DIRECTOR NOTE (stays in effect until the user changes or clears it): {b['director_note']}"})

    # One-shot commands injected into send_hist only — never saved to permanent history
    if oneshot_cmds:
        override = {"role": "system", "content": f"COMMAND OVERRIDE\nCommands: {' | '.join(oneshot_cmds)}"}
        send_hist.append(override)

    direction = ooc_direction(cleaned)
    if direction:
        send_hist.append(direction)

    send_hist.append({"role": "user", "content": cleaned})
    b["history"].append({"role": "user", "content": cleaned})

    def finish(full: str, served_by: str) -> dict:
        turn_counter = commit_turn(
            data.branch_id, sys_msg(bot["content"]),
            [{"role": "user", "content": cleaned}, {"role": "assistant", "content": full, "model": served_by}],
            b["director_note"] if b["director_note"] != note_before else None)
        needs_mem = turn_counter % MEM_INTERVAL == 0
        touch_chat(chat_id)
        set_active_branch(chat_id, data.branch_id)
        return {'type': 'done', 'needs_memory': needs_mem, 'turn_counter': turn_counter}

    if x_phase == "prepare":
        return {"messages": send_hist}
    if x_phase == "commit":
        return finish(reply_text(data.reply), data.served_by)

    async def stream():
        full = ""
        try:
            reply = stream_chat(llm, send_hist, user_id)
            async for chunk in reply:
                if chunk is KEEPALIVE:
                    yield ": keepalive\n\n"
                    continue
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    full += delta
                    yield f"data: {json.dumps({'type':'delta','content':delta})}\n\n"
            yield f"data: {json.dumps(finish(full, reply.model))}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type':'error','message':error_text(e)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")

# ── RETRY (NEW BRANCH) ────────────────────────────────────────────────────────
@app.post("/chats/{chat_id}/retry")
async def retry_message(chat_id: str, data: RetryMsg,
                        llm: list = Depends(llm_candidates),
                        x_phase: str = Header(default=""),
                        user_id: str = Depends(require_user)):
    chat_owned(chat_id, user_id)
    parent = get_branch_data(data.branch_id)
    hist_base = parent["history"][:-1] if parent["history"] and parent["history"][-1]["role"] == "assistant" else parent["history"]
    send_hist = build_send_history(hist_base, parent["memory"])
    if parent["director_note"]:
        send_hist.append({"role": "system", "content": f"ONGOING DIRECTOR NOTE (stays in effect until the user changes or clears it): {parent['director_note']}"})
    last_user = next((m["content"] for m in reversed(hist_base) if m["role"] == "user"), "")
    direction = ooc_direction(last_user)
    if direction:
        send_hist.append(direction)
    if data.hint:
        send_hist.append({"role": "system", "content": f"RETRY DIRECTION: {data.hint}"})

    new_bid = str(uuid.uuid4()); n = ts()

    def finish(full: str, served_by: str) -> dict:
        new_hist = hist_base + [{"role": "assistant", "content": full, "model": served_by}]
        needs_mem = parent["turn_counter"] % MEM_INTERVAL == 0
        def _persist():
            conn = get_db()
            q(conn, "INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?,?)",
              (new_bid, chat_id, data.branch_id, len(hist_base), json.dumps(new_hist), parent["memory"], parent["turn_counter"], n, n, parent["director_note"]))
            q(conn, "UPDATE chats SET updated_at=? WHERE id=?", (ts(), chat_id))
            conn.commit(); conn.close()
        with_db_retry(_persist)
        set_active_branch(chat_id, new_bid)
        return {'type': 'done', 'branch_id': new_bid, 'needs_memory': needs_mem}

    if x_phase == "prepare":
        return {"messages": send_hist}
    if x_phase == "commit":
        return finish(reply_text(data.reply), data.served_by)

    async def stream():
        full = ""
        try:
            reply = stream_chat(llm, send_hist, user_id)
            async for chunk in reply:
                if chunk is KEEPALIVE:
                    yield ": keepalive\n\n"
                    continue
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    full += delta
                    yield f"data: {json.dumps({'type':'delta','content':delta})}\n\n"
            yield f"data: {json.dumps(finish(full, reply.model))}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type':'error','message':error_text(e)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")

# ── UNDO ──────────────────────────────────────────────────────────────────────
@app.post("/branches/{branch_id}/undo")
def undo(branch_id: str, user_id: str = Depends(require_user)):
    branch_owned(branch_id, user_id)
    with branch_lock(branch_id):
        b = get_branch_data(branch_id)
        h = b["history"]
        if len(h) > 2:
            if h[-1]["role"] == "assistant": h.pop()
            if h and h[-1]["role"] == "user": h.pop()
            if h and h[-1]["role"] == "system" and "COMMAND OVERRIDE" in h[-1].get("content", ""): h.pop()
        turns = max(0, b["turn_counter"] - 1)
        save_branch(branch_id, h, b["memory"], turns, b["director_note"])
    return {"ok": True, "history": h}

# ── MEMORY ────────────────────────────────────────────────────────────────────
@app.post("/branches/{branch_id}/memory")
def update_memory(branch_id: str, data: Optional[MemoryCommit] = None, llm: list = Depends(llm_candidates),
                  x_use_rag: str = Header(default="false"), x_embed_token: str = Header(default=""),
                  x_phase: str = Header(default=""),
                  user_id: str = Depends(require_user)):
    branch_owned(branch_id, user_id)
    b = get_branch_data(branch_id)
    if x_phase == "prepare":
        return {"messages": memory_prompt(b["history"], b["memory"], b["director_note"])}
    try:
        if x_phase == "commit":
            new_mem, new_note = parse_memory_reply(reply_text(data.reply if data else None), b["director_note"])
        else:
            new_mem, new_note = do_memory_update(b["history"], b["memory"], llm, user_id, b["director_note"])
        with branch_lock(branch_id):
            fresh = get_branch_data(branch_id)
            new_note = new_note if fresh["director_note"] == b["director_note"] else fresh["director_note"]
            save_memory(branch_id, new_mem, new_note)
        if x_use_rag.lower() == "true" and x_embed_token:
            # The memory document above is already saved — a broken/unauthorized
            # embed token must not turn this into a reported failure.
            try:
                store_memory_chunk(branch_id, new_mem, x_embed_token)
            except Exception as e:
                log_api_error(user_id, "embedding", "gemini", EMBED_MODEL, e, x_embed_token)
        return {"ok": True, "memory": new_mem, "director_note": new_note}
    except Exception as e:
        raise HTTPException(500, error_text(e))

# ── BOOKMARKS ─────────────────────────────────────────────────────────────────
@app.get("/chats/{chat_id}/bookmarks")
def list_bookmarks(chat_id: str, user_id: str = Depends(require_user)):
    chat_owned(chat_id, user_id)
    conn = get_db()
    r = rows(conn, "SELECT * FROM bookmarks WHERE chat_id=? ORDER BY created_at DESC", (chat_id,), cols=TABLE_COLS["bookmarks"])
    conn.close()
    for bm in r: bm["history"] = json.loads(bm["history"])
    return r

@app.post("/chats/{chat_id}/bookmarks")
def create_bookmark(chat_id: str, data: BookmarkCreate, user_id: str = Depends(require_user)):
    chat_owned(chat_id, user_id)
    b = get_branch_data(data.branch_id)
    conn = get_db(); bm_id = str(uuid.uuid4()); n = ts()
    q(conn, "INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?)",
      (bm_id, chat_id, data.branch_id, data.label, json.dumps(b["history"]), b["memory"], b["turn_counter"], n))
    conn.commit(); conn.close()
    return {"id": bm_id, "label": data.label, "created_at": n}

@app.post("/bookmarks/{bookmark_id}/restore")
def restore_bookmark(bookmark_id: str, user_id: str = Depends(require_user)):
    bm = bookmark_owned(bookmark_id, user_id)
    conn = get_db()
    new_bid = str(uuid.uuid4()); n = ts()
    q(conn, "INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?,?)",
      (new_bid, bm["chat_id"], "", 0, bm["history"], bm["memory"], bm["turn_counter"], n, n, ""))
    conn.commit(); conn.close()
    set_active_branch(bm["chat_id"], new_bid)
    return {"branch_id": new_bid}

@app.delete("/bookmarks/{bookmark_id}")
def delete_bookmark(bookmark_id: str, user_id: str = Depends(require_user)):
    bookmark_owned(bookmark_id, user_id)
    conn = get_db(); q(conn, "DELETE FROM bookmarks WHERE id=?", (bookmark_id,)); conn.commit(); conn.close(); return {"ok": True}


# ── EDIT MESSAGE IN BRANCH ────────────────────────────────────────────────────
class EditMessage(BaseModel):
    visible_index: int  # index in visible (user+assistant only) messages
    new_content: str

@app.post("/branches/{branch_id}/edit-message")
def edit_message(branch_id: str, data: EditMessage, user_id: str = Depends(require_user)):
    branch_owned(branch_id, user_id)
    with branch_lock(branch_id):
        b = get_branch_data(branch_id)
        h = b["history"]
        # Get visible messages with their actual history indices
        visible_indices = [i for i, m in enumerate(h) if m["role"] in ("user", "assistant")]
        if data.visible_index >= len(visible_indices):
            raise HTTPException(400, "Message index out of range")
        actual_index = visible_indices[data.visible_index]
        h[actual_index]["content"] = data.new_content
        save_branch(branch_id, h, b["memory"], b["turn_counter"], b["director_note"])
    return {"ok": True, "history": h}


# ── EDIT USER MESSAGE (streaming, creates new branch) ────────────────────────
class EditUserMsg(BaseModel):
    branch_id: str
    visible_index: int  # index of the user message being edited
    new_content: str
    reply: Optional[str] = None; served_by: str = ""

@app.post("/chats/{chat_id}/edit-user")
async def edit_user_message(chat_id: str, data: EditUserMsg,
                            llm: list = Depends(llm_candidates),
                            x_phase: str = Header(default=""),
                            user_id: str = Depends(require_user)):
    chat_owned(chat_id, user_id)
    parent = get_branch_data(data.branch_id)
    h = parent["history"]

    # Find actual history index for the visible user message
    visible_indices = [i for i, m in enumerate(h) if m["role"] in ("user", "assistant")]
    if data.visible_index >= len(visible_indices):
        raise HTTPException(400, "Message index out of range")
    actual_idx = visible_indices[data.visible_index]

    # New history = everything before that user message + edited user message
    hist_base = h[:actual_idx] + [{"role": "user", "content": data.new_content}]
    send_hist = build_send_history(hist_base, parent["memory"])
    if parent["director_note"]:
        send_hist.append({"role": "system", "content": f"ONGOING DIRECTOR NOTE (stays in effect until the user changes or clears it): {parent['director_note']}"})

    direction = ooc_direction(data.new_content)
    if direction:
        send_hist.append(direction)

    new_bid = str(uuid.uuid4()); n = ts()

    def finish(full: str, served_by: str) -> dict:
        new_hist = hist_base + [{"role": "assistant", "content": full, "model": served_by}]
        needs_mem = parent["turn_counter"] % MEM_INTERVAL == 0
        def _persist():
            conn = get_db()
            q(conn, "INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?,?)",
              (new_bid, chat_id, data.branch_id, actual_idx, json.dumps(new_hist), parent["memory"], parent["turn_counter"], n, n, parent["director_note"]))
            q(conn, "UPDATE chats SET updated_at=? WHERE id=?", (ts(), chat_id))
            conn.commit(); conn.close()
        with_db_retry(_persist)
        set_active_branch(chat_id, new_bid)
        return {'type': 'done', 'branch_id': new_bid, 'needs_memory': needs_mem}

    if x_phase == "prepare":
        return {"messages": send_hist}
    if x_phase == "commit":
        return finish(reply_text(data.reply), data.served_by)

    async def stream():
        full = ""
        try:
            reply = stream_chat(llm, send_hist, user_id)
            async for chunk in reply:
                if chunk is KEEPALIVE:
                    yield ": keepalive\n\n"
                    continue
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    full += delta
                    yield f"data: {json.dumps({'type':'delta','content':delta})}\n\n"
            yield f"data: {json.dumps(finish(full, reply.model))}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type':'error','message':error_text(e)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


# ── TEST CHAT (bare, no bot/memory/system prompt) ─────────────────────────────
class TestMsg(BaseModel):
    messages: list  # full conversation history [{role, content}]

@app.post("/test-chat")
async def test_chat(data: TestMsg,
                    llm: list = Depends(llm_candidates),
                    user_id: str = Depends(require_user)):
    async def stream():
        try:
            async for chunk in stream_chat(llm, data.messages, user_id):
                if chunk is KEEPALIVE:
                    yield ": keepalive\n\n"
                    continue
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield f"data: {json.dumps({'type':'delta','content':delta})}\n\n"
            yield f"data: {json.dumps({'type':'done'})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type':'error','message':error_text(e)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")

# ── AI CHAT (plain assistant, no bot/persona) ─────────────────────────────────
@app.get("/ai-chats")
def list_ai_chats(user_id: str = Depends(require_user)):
    conn = get_db()
    r = rows(conn, "SELECT id,name,created_at,updated_at FROM ai_chats WHERE user_id=? ORDER BY updated_at DESC",
             (user_id,), cols=["id", "name", "created_at", "updated_at"])
    conn.close()
    return r

@app.post("/ai-chats")
def create_ai_chat(data: AIChatCreate, user_id: str = Depends(require_user)):
    conn = get_db(); cid = str(uuid.uuid4()); n = ts()
    q(conn, "INSERT INTO ai_chats VALUES (?,?,?,?,?,?)", (cid, data.name, "[]", n, n, user_id))
    conn.commit(); conn.close()
    return {"id": cid, "name": data.name, "created_at": n, "updated_at": n}

@app.get("/ai-chats/{chat_id}")
def get_ai_chat(chat_id: str, user_id: str = Depends(require_user)):
    c = ai_chat_owned(chat_id, user_id)
    c["history"] = json.loads(c["history"])
    return c

@app.put("/ai-chats/{chat_id}/rename")
def rename_ai_chat(chat_id: str, data: Rename, user_id: str = Depends(require_user)):
    conn = get_db(); ai_chat_owned(chat_id, user_id, conn)
    q(conn, "UPDATE ai_chats SET name=?,updated_at=? WHERE id=?", (data.name, ts(), chat_id))
    conn.commit(); conn.close()
    return {"ok": True}

@app.delete("/ai-chats/{chat_id}")
def delete_ai_chat(chat_id: str, user_id: str = Depends(require_user)):
    conn = get_db(); ai_chat_owned(chat_id, user_id, conn)
    q(conn, "DELETE FROM ai_chats WHERE id=?", (chat_id,))
    conn.commit(); conn.close()
    return {"ok": True}

@app.post("/ai-chats/{chat_id}/send")
async def send_ai_message(chat_id: str, data: AIChatSendMsg,
                          llm: list = Depends(llm_candidates),
                          x_phase: str = Header(default=""),
                          user_id: str = Depends(require_user)):
    c = ai_chat_owned(chat_id, user_id)
    history = json.loads(c["history"])
    if not history:
        history.append({"role": "system", "content": AI_CHAT_SYSTEM_PROMPT})

    history.append({"role": "user", "content": ai_msg_content(data.content, data.images)})
    send_hist = build_send_history(history, "")

    def finish(full: str) -> dict:
        history.append({"role": "assistant", "content": full})
        conn = get_db()
        q(conn, "UPDATE ai_chats SET history=?,updated_at=? WHERE id=?", (json.dumps(history), ts(), chat_id))
        conn.commit(); conn.close()
        return {'type': 'done'}

    if x_phase == "prepare":
        return {"messages": send_hist}
    if x_phase == "commit":
        return finish(reply_text(data.reply))

    async def stream():
        full = ""
        try:
            async for chunk in stream_chat(llm, send_hist, user_id):
                if chunk is KEEPALIVE:
                    yield ": keepalive\n\n"
                    continue
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    full += delta
                    yield f"data: {json.dumps({'type':'delta','content':delta})}\n\n"
            yield f"data: {json.dumps(finish(full))}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type':'error','message':error_text(e)})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")

# ── MIGRATION ENDPOINT ────────────────────────────────────────────────────────
@app.post("/branches/{branch_id}/restore-history")
def restore_history(branch_id: str, data: RestoreHistory, user_id: str = Depends(require_user)):
    branch_owned(branch_id, user_id)
    conn = get_db()
    q(conn, "UPDATE branches SET history=?,memory=?,turn_counter=?,updated_at=? WHERE id=?",
      (json.dumps(data.history), data.memory, data.turn_counter, ts(), branch_id))
    conn.commit(); conn.close()
    return {"ok": True}
