"""只读检查文献库目录及数据库和原件的配对情况。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import config, library


def resolve_directory(value: str) -> Path:
    value = value.strip().strip('"')
    if not value:
        return config.DEFAULT_DATA_DIR
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("请输入本机目录的绝对路径")
    path = path.resolve()
    if path.name.lower() == config.DB_PATH.name.lower() and (path.is_file() or not path.exists()):
        return path.parent
    if path.name.lower() == "files" and ((path.parent / "litvault.db").is_file() or
                                         (path.is_dir() and any(entry.is_file() for entry in path.iterdir()))):
        return path.parent
    return path


def inspect_directory(directory: Path) -> dict[str, Any]:
    database = directory / "litvault.db"
    originals = directory / "files"
    result: dict[str, Any] = {
        "directory": str(directory),
        "database": str(database),
        "originals": str(originals),
        "documents": 0,
        "matched": 0,
        "unregistered": 0,
        "missing": [],
    }
    if directory.exists() and not directory.is_dir():
        raise ValueError("请选择文枢文献库目录，或其中的 litvault.db")
    files = {
        entry.relative_to(originals).as_posix(): entry.stat().st_size
        for entry in originals.rglob("*")
        if entry.is_file() and not any(part.startswith(".upload-") for part in entry.relative_to(originals).parts)
    }
    if not database.exists():
        if files:
            return result | {"state": "originals_only", "unregistered": len(files)}
        if directory.exists() and any(directory.iterdir()):
            return result | {"state": "unrelated"}
        return result | {"state": "new"}
    uri = database.as_uri() + "?mode=ro"
    # A closed WAL database may need to create SHM to open in read-only mode.
    # immutable is safe only when there is no WAL content to replay.
    try:
        rows = _document_rows(uri)
    except sqlite3.OperationalError:
        wal = database.with_name(database.name + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise
        rows = _document_rows(database.as_uri() + "?immutable=1")
    names = {name for name, _ in rows}
    missing = []
    for name, size in rows:
        try:
            library.original_path(originals, name)
        except ValueError:
            missing.append(name)
            continue
        if name not in files or (size and files[name] != size):
            missing.append(name)
    unmatched = len(set(files) - names)
    state = "incomplete" if missing else "originals_only" if not rows and files else "ready" if rows else "empty"
    return result | {
        "state": state,
        "documents": len(rows),
        "matched": len(rows) - len(missing),
        "unregistered": unmatched,
        "missing": missing[:5],
    }


def _document_rows(uri: str) -> list[tuple[str, int]]:
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        tables = {name for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('schema_meta','documents','chunks')"
        )}
        row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone() if len(tables) == 3 else None
        if not row or not 1 <= int(row[0]) <= config.SCHEMA_VERSION:
            raise ValueError("目标文件不是兼容的文枢数据库")
        return conn.execute("SELECT stored_name, file_size FROM documents").fetchall()
