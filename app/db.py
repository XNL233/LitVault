"""SQLite 数据层：元数据、全文索引（FTS5）、会话、任务、审计。"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import DB_PATH, SCHEMA_VERSION
from .text import index_tokens
from .topics import infer_topics

_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    sha256 TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '[]',
    year INTEGER,
    venue TEXT NOT NULL DEFAULT '',
    doi TEXT NOT NULL DEFAULT '',
    abstract TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '[]',
    doc_type TEXT NOT NULL DEFAULT 'paper',
    language TEXT NOT NULL DEFAULT 'zh',
    summary TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '{}',
    toc TEXT NOT NULL DEFAULT '[]',
    collection TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    supersedes TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    expiry_date TEXT NOT NULL DEFAULT '',
    confidentiality TEXT NOT NULL DEFAULT 'internal',
    allow_retrieval INTEGER NOT NULL DEFAULT 1,
    needs_ocr INTEGER NOT NULL DEFAULT 0,
    token_count INTEGER NOT NULL DEFAULT 0,
    llm_model TEXT NOT NULL DEFAULT '',
    embedding_model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    processed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_docs_status ON documents(status);
CREATE INDEX IF NOT EXISTS idx_docs_year ON documents(year);
CREATE INDEX IF NOT EXISTS idx_docs_collection ON documents(collection);

CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    page INTEGER,
    page_end INTEGER,
    section TEXT NOT NULL DEFAULT '',
    section_level INTEGER NOT NULL DEFAULT 1,
    tokens TEXT NOT NULL DEFAULT '',
    embedding BLOB,
    dim INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, ord);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    tokens,
    chunk_id UNINDEXED,
    doc_id UNINDEXED,
    page UNINDEXED,
    section UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS doc_vectors (
    doc_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'summary',
    text TEXT NOT NULL DEFAULT '',
    embedding BLOB,
    dim INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '新对话',
    scope TEXT NOT NULL DEFAULT '{}',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]',
    mode TEXT NOT NULL DEFAULT 'answer',
    model TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'ingest',
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_doc ON jobs(doc_id, created_at);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    template TEXT NOT NULL,
    brief TEXT NOT NULL,
    source_ids TEXT NOT NULL DEFAULT '[]',
    job_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_sections (
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    ord INTEGER NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL DEFAULT '',
    sources TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(report_id, key)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL DEFAULT 'local',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_at);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    display_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_login TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:14]}"


def connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("infer_categories", 4, lambda *v: json.dumps(infer_topics(*v), ensure_ascii=False), deterministic=True)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=8000")
    # FTS5 批量删除/合并会用到 SQLite 临时文件；部分受限环境（沙箱、只读 TEMP）
    # 无法创建临时文件，会报 "unable to open database file"。放内存里可彻底规避。
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def init_db() -> None:
    global _initialized
    with _init_lock:
        if _initialized:
            return
        with closing(connect()) as conn, conn:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
            version = int(row[0]) if row else 1
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"数据库版本 {version} 高于当前应用支持的版本 {SCHEMA_VERSION}")
            if version < 2:
                _migrate_v2(conn)
            if version < 3:
                conn.execute("ALTER TABLE reports ADD COLUMN basis_ids TEXT NOT NULL DEFAULT '[]'")
                conn.execute("ALTER TABLE documents ADD COLUMN categories TEXT NOT NULL DEFAULT '[]'")
                conn.execute("ALTER TABLE documents ADD COLUMN categories_manual INTEGER NOT NULL DEFAULT 0")
                conn.execute("UPDATE documents SET categories=infer_categories(title,filename,keywords,abstract)")
                conn.execute("""CREATE TRIGGER documents_categories_update
                    AFTER UPDATE OF title,filename,keywords,abstract,categories_manual ON documents
                    WHEN NEW.categories_manual=0 BEGIN
                    UPDATE documents SET categories=infer_categories(NEW.title,NEW.filename,NEW.keywords,NEW.abstract)
                    WHERE id=NEW.id; END""")
            if version < 4:
                conn.execute("ALTER TABLE conversations ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
                conn.execute("CREATE INDEX conversations_owner ON conversations(owner_id, updated_at)")
            if version < SCHEMA_VERSION or row is None:
                conn.execute(
                    "INSERT INTO schema_meta(key, value) VALUES('version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(SCHEMA_VERSION),),
                )
        _initialized = True


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """将旧片段的词元写回主表，并用触发器在同一事务内维护全文索引。"""
    conn.create_function("index_tokens", 1, index_tokens, deterministic=True)
    conn.execute("""
        CREATE TABLE chunks_v2 (
            rowid INTEGER PRIMARY KEY,
            id TEXT UNIQUE NOT NULL,
            doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            ord INTEGER NOT NULL,
            text TEXT NOT NULL,
            page INTEGER,
            page_end INTEGER,
            section TEXT NOT NULL DEFAULT '',
            section_level INTEGER NOT NULL DEFAULT 1,
            tokens TEXT NOT NULL DEFAULT '',
            embedding BLOB,
            dim INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        INSERT INTO chunks_v2(rowid,id,doc_id,ord,text,page,page_end,section,section_level,tokens,embedding,dim,created_at)
        SELECT rowid,id,doc_id,ord,text,page,page_end,section,section_level,index_tokens(text),embedding,dim,created_at
        FROM chunks
    """)
    conn.execute("DROP TABLE chunks")
    conn.execute("ALTER TABLE chunks_v2 RENAME TO chunks")
    conn.execute("CREATE INDEX idx_chunks_doc ON chunks(doc_id, ord)")
    conn.execute("DELETE FROM chunks_fts")
    conn.execute(
        "INSERT INTO chunks_fts(rowid,text,tokens,chunk_id,doc_id,page,section) "
        "SELECT rowid,text,tokens,id,doc_id,page,section FROM chunks"
    )
    conn.execute("""
        CREATE TRIGGER chunks_fts_insert AFTER INSERT ON chunks BEGIN
            INSERT INTO chunks_fts(rowid,text,tokens,chunk_id,doc_id,page,section)
            VALUES(new.rowid,new.text,new.tokens,new.id,new.doc_id,new.page,new.section);
        END
    """)
    conn.execute("""
        CREATE TRIGGER chunks_fts_delete AFTER DELETE ON chunks BEGIN
            DELETE FROM chunks_fts WHERE rowid=old.rowid;
        END
    """)
    conn.execute("""
        CREATE TRIGGER chunks_fts_update AFTER UPDATE OF text,tokens,id,doc_id,page,section ON chunks BEGIN
            DELETE FROM chunks_fts WHERE rowid=old.rowid;
            INSERT INTO chunks_fts(rowid,text,tokens,chunk_id,doc_id,page,section)
            VALUES(new.rowid,new.text,new.tokens,new.id,new.doc_id,new.page,new.section);
        END
    """)
    conn.execute("CREATE INDEX idx_docs_library ON documents(archived, created_at, id)")
    conn.execute("CREATE INDEX idx_docs_retrieval ON documents(status, allow_retrieval, archived, collection)")
    conn.execute("ALTER TABLE documents ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0")


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    init_db()
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query(sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    with get_db() as conn:
        return list(conn.execute(sql, tuple(params)).fetchall())


def query_one(sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    with get_db() as conn:
        return conn.execute(sql, tuple(params)).fetchone()


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    with get_db() as conn:
        cur = conn.execute(sql, tuple(params))
        return cur.lastrowid or 0


def execute_many(sql: str, rows: Iterable[Iterable[Any]]) -> None:
    with get_db() as conn:
        conn.executemany(sql, rows)


def scalar(sql: str, params: Iterable[Any] = (), default: Any = 0) -> Any:
    row = query_one(sql, params)
    if row is None:
        return default
    value = row[0]
    return default if value is None else value


# ---------- settings ----------

def get_settings_map() -> dict[str, Any]:
    try:
        rows = query("SELECT key, value FROM settings")
    except Exception:
        return {}
    out: dict[str, Any] = {}
    for r in rows:
        raw = r["value"]
        try:
            out[r["key"]] = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            out[r["key"]] = raw
    return out


def set_settings(values: dict[str, Any]) -> None:
    with get_db() as conn:
        for k, v in values.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, json.dumps(v, ensure_ascii=False)),
            )
        conn.commit()


# ---------- serialization ----------

_JSON_FIELDS = ("authors", "keywords", "toc", "tags", "categories", "summary_json")


def doc_to_dict(row: sqlite3.Row | None, *, full: bool = True) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for key in (_JSON_FIELDS if full else ("authors", "keywords", "tags", "categories")):
        if key in d:
            fallback = "{}" if key == "summary_json" else "[]"
            try:
                d[key] = json.loads(d[key] or fallback)
            except (json.JSONDecodeError, TypeError):
                d[key] = {} if key == "summary_json" else []
    for key in ("favorite", "archived", "allow_retrieval", "needs_ocr"):
        if key in d:
            d[key] = bool(d[key])
    if not full:
        d.pop("summary", None)
        d.pop("summary_json", None)
        d.pop("toc", None)
    return d


def get_document(doc_id: str, *, full: bool = True) -> dict[str, Any] | None:
    return doc_to_dict(query_one("SELECT * FROM documents WHERE id=?", (doc_id,)), full=full)


def get_documents(doc_ids: list[str], *, full: bool = True) -> dict[str, dict[str, Any]]:
    if not doc_ids:
        return {}
    rows = query("SELECT * FROM documents WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(doc_ids),))
    return {r["id"]: doc_to_dict(r, full=full) for r in rows}


def delete_documents(doc_ids: list[str]) -> list[sqlite3.Row]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        deleted = []
        for doc_id in dict.fromkeys(doc_ids):
            row = conn.execute(
                "DELETE FROM documents WHERE id=? RETURNING id, title, stored_name", (doc_id,)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM jobs WHERE doc_id=?", (doc_id,))
                deleted.append(row)
        return deleted


# ---------- audit ----------

def audit(action: str, target: str = "", detail: str = "", actor: str = "local", ip: str = "") -> None:
    try:
        execute(
            "INSERT INTO audit_logs(actor, action, target, detail, ip, created_at) VALUES(?,?,?,?,?,?)",
            (actor, action, target, detail[:2000], ip, now_iso()),
        )
    except Exception:
        pass
