"""文献原件与数据库记录的协同维护。"""
from __future__ import annotations

import logging
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from sqlite3 import Row
from threading import RLock

from . import config, db
from .embeddings import chunk_index, summary_index
from .text import safe_filename

file_lock = RLock()
log = logging.getLogger(__name__)


def upload_filename(name: str) -> str:
    """Preserve a valid original basename, including Unicode and extension case."""
    basename = PureWindowsPath(name).name
    if (
        not basename or basename in {".", ".."} or basename.endswith((" ", "."))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', basename)
        or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", basename.split(".", 1)[0].rstrip(), re.I)
    ):
        raise ValueError("原文件名不能用于本地存储，请修改后重新上传")
    return basename


def original_path(root: Path, stored_name: str) -> Path:
    parts = stored_name.split("/")
    if any(part != upload_filename(part) for part in parts):
        raise ValueError("文献原件路径无效")
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("文献原件路径不在存储目录内")
    return path


def chinese_filename(title: str, suffix: str) -> str:
    stem = re.sub(r"\s+", " ", title).strip(' "\u201c\u201d')
    if stem.lower().endswith(suffix.lower()):
        stem = stem[:-len(suffix)]
    stem = safe_filename(stem).rstrip(". ")
    return upload_filename(stem + suffix)


def unlink_original(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
        if path.parent != config.FILES_DIR:
            try:
                path.parent.rmdir()
            except OSError:
                pass
    except OSError:
        log.warning("无法清理旧文献原件路径：%s", path)


@contextmanager
def rename_original(conn, doc_id: str, stored_name: str, filename: str):
    """Stage the new name while the old path remains valid; caller commits before cleanup."""
    source = original_path(config.FILES_DIR, stored_name)
    if filename == source.name:
        yield stored_name
        return
    new_name = filename
    target = original_path(config.FILES_DIR, new_name)
    if target != source and (
        target.exists() or conn.execute(
            "SELECT 1 FROM documents WHERE stored_name=? COLLATE NOCASE AND id<>?", (new_name, doc_id)
        ).fetchone()
    ):
        new_name = f"{doc_id}/{filename}"
        target = original_path(config.FILES_DIR, new_name)
    if target == source:
        yield new_name
        return
    target.parent.mkdir(exist_ok=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"目标文件名已占用：{filename}")
    try:
        try:
            os.link(source, target)
        except OSError:
            with source.open("rb") as original, target.open("xb") as copy:
                try:
                    shutil.copyfileobj(original, copy)
                except BaseException:
                    copy.close()
                    unlink_original(target)
                    raise
        try:
            yield new_name
        except BaseException:
            unlink_original(target)
            raise
    finally:
        if target.parent != config.FILES_DIR and not target.exists():
            try:
                target.parent.rmdir()
            except OSError:
                pass


def delete_documents(doc_ids: list[str]) -> list[Row]:
    with file_lock:
        deleted = db.delete_documents(doc_ids)
        for doc in deleted:
            original = original_path(config.FILES_DIR, doc["stored_name"])
            paths = [original]
            paths.extend(config.PAGE_CACHE_DIR.glob(f"{doc['id']}_p*_w*.png"))
            paths.extend(config.PAGE_CACHE_DIR.glob(f"{doc['id']}_figures_*.json"))
            for path in paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning("无法清理已删除文献的文件：%s", path)
            if original.parent != config.FILES_DIR:
                try:
                    original.parent.rmdir()
                except OSError:
                    pass
        if deleted:
            chunk_index.invalidate()
            summary_index.invalidate()
        return deleted
