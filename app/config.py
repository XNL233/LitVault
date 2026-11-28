"""全局配置：环境变量提供默认值，网页设置写入数据库后可覆盖。"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_CONFIG = BASE_DIR / ".litvault-storage.json"
load_dotenv(BASE_DIR / ".env")
DATA_DIR_FROM_ENV = bool(os.environ.get("LITVAULT_DATA_DIR"))

APP_NAME = "文枢 LitVault"
APP_SLOGAN = "把散落的 PDF，变成可检索、可追问、可溯源的研究助手"
VERSION = "2.0.0"
SCHEMA_VERSION = 4


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def saved_data_dir() -> str:
    """读取网页里保存的数据目录；文件损坏/路径非法时回退默认目录，避免启动失败。"""
    if not STORAGE_CONFIG.is_file():
        return ""
    try:
        raw = json.loads(STORAGE_CONFIG.read_text(encoding="utf-8"))
        value = str((raw or {}).get("data_dir") or "").strip()
    except (OSError, ValueError, TypeError, AttributeError):
        return ""
    if not value:
        return ""
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        return ""
    return str(candidate)


default_data_dir = os.getenv("LITVAULT_DATA_DIR") or str(BASE_DIR / "data")
DEFAULT_DATA_DIR = (BASE_DIR / Path(default_data_dir).expanduser()).resolve()
configured_data_dir = default_data_dir if DATA_DIR_FROM_ENV else (saved_data_dir() or default_data_dir)
DATA_DIR = (BASE_DIR / Path(configured_data_dir).expanduser()).resolve()

FILES_DIR = DATA_DIR / "files"
PAGE_CACHE_DIR = DATA_DIR / "pagecache"
EXPORT_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "litvault.db"
WEB_DIR = BASE_DIR / "web"

for _d in (DATA_DIR, FILES_DIR, PAGE_CACHE_DIR, EXPORT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DISCLAIMER_DEFAULT = os.getenv(
    "DISCLAIMER",
    "研究解读基于所引文献，重要结论请核对原文。",
)

AUTH_ENABLED = env_bool("AUTH_ENABLED", False)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
MAX_UPLOAD_MB = env_int("MAX_UPLOAD_MB", 120)
HOST = os.getenv("LITVAULT_HOST", "127.0.0.1")
PORT = env_int("LITVAULT_PORT", 8862)
# 只有部署在可信反向代理之后才置 true；否则 X-Forwarded-For 可被伪造。
TRUST_PROXY = env_bool("LITVAULT_TRUST_PROXY", False)
# 通过 HTTPS 访问时置 true；也可由 auth 路由根据请求 scheme 自动判断。
COOKIE_SECURE = env_bool("LITVAULT_COOKIE_SECURE", False)

# key -> (env name, default)
DEFAULTS: dict[str, Any] = {
    "llm.provider": os.getenv("LLM_PROVIDER", "deepseek"),
    "llm.base_url": os.getenv("LLM_BASE_URL", "https://api.deepseek.com"),
    "llm.model": os.getenv("LLM_MODEL", "deepseek-flash"),
    "llm.api_key": os.getenv("DEEPSEEK_API_KEY", "") or os.getenv("LLM_API_KEY", ""),
    "llm.thinking": env_bool("LLM_THINKING", False),
    "llm.temperature": env_float("LLM_TEMPERATURE", 0.2),
    "llm.max_tokens": env_int("LLM_MAX_TOKENS", 3000),
    "embedding.provider": os.getenv("EMBEDDING_PROVIDER", "auto"),
    "embedding.base_url": os.getenv("EMBEDDING_BASE_URL", ""),
    "embedding.model": os.getenv("EMBEDDING_MODEL", ""),
    "embedding.api_key": os.getenv("EMBEDDING_API_KEY", ""),
    "embedding.dim": env_int("EMBEDDING_DIM", 512),
    "retrieval.top_k": env_int("RETRIEVAL_TOP_K", 8),
    "retrieval.candidates": env_int("RETRIEVAL_CANDIDATES", 80),
    "retrieval.vector_weight": env_float("RETRIEVAL_VECTOR_WEIGHT", 0.55),
    "retrieval.keyword_weight": env_float("RETRIEVAL_KEYWORD_WEIGHT", 0.45),
    "retrieval.min_score": env_float("RETRIEVAL_MIN_SCORE", 0.18),
    "chat.max_context_chars": env_int("CHAT_MAX_CONTEXT_CHARS", 9000),
    "chat.temperature": env_float("LLM_TEMPERATURE", 0.2),
    "chat.disclaimer": DISCLAIMER_DEFAULT,
    "security.audit_queries": env_bool("AUDIT_LOG_QUERIES", True),
}

SECRET_KEYS = {"llm.api_key", "embedding.api_key"}

# 设置项中文标签，供设置页自动生成表单
SETTING_META: dict[str, dict[str, Any]] = {
    "llm.provider": {"label": "大模型服务商", "type": "select", "options": ["deepseek", "openai", "ollama", "mock"], "group": "llm"},
    "llm.base_url": {"label": "接口地址", "type": "text", "placeholder": "https://api.deepseek.com", "group": "llm"},
    "llm.model": {"label": "模型名称", "type": "text", "placeholder": "deepseek-flash", "group": "llm"},
    "llm.api_key": {"label": "API Key", "type": "password", "placeholder": "sk-...（留空为演示模式）", "group": "llm"},
    "llm.thinking": {"label": "深度思考", "type": "bool", "hint": "结构化抽取建议关闭；开启可提升复杂分析质量但更慢", "group": "llm"},
    "llm.temperature": {"label": "温度", "type": "number", "min": 0, "max": 2, "step": 0.1, "group": "llm"},
    "llm.max_tokens": {"label": "最大输出 tokens", "type": "number", "min": 256, "max": 65536, "step": 256, "group": "llm"},
    "embedding.provider": {"label": "向量服务商", "type": "select", "options": ["auto", "openai", "ollama", "hash"], "group": "embedding"},
    "embedding.base_url": {"label": "向量接口地址", "type": "text", "placeholder": "留空跟随大模型 / Ollama", "group": "embedding"},
    "embedding.model": {"label": "向量模型", "type": "text", "placeholder": "如 BAAI/bge-m3、text-embedding-3-small", "group": "embedding"},
    "embedding.api_key": {"label": "向量 API Key", "type": "password", "group": "embedding"},
    "embedding.dim": {"label": "哈希向量维度", "type": "number", "min": 64, "max": 4096, "step": 64, "hint": "仅内置哈希向量使用", "group": "embedding"},
    "retrieval.top_k": {"label": "问答引用条数", "type": "number", "min": 3, "max": 20, "group": "retrieval"},
    "retrieval.candidates": {"label": "单路召回数量", "type": "number", "min": 20, "max": 300, "group": "retrieval"},
    "retrieval.vector_weight": {"label": "向量权重", "type": "number", "min": 0, "max": 1, "step": 0.05, "group": "retrieval"},
    "retrieval.keyword_weight": {"label": "关键词权重", "type": "number", "min": 0, "max": 1, "step": 0.05, "group": "retrieval"},
    "retrieval.min_score": {"label": "拒答阈值", "type": "number", "min": 0, "max": 1, "step": 0.01, "group": "retrieval"},
    "chat.max_context_chars": {"label": "上下文预算（字符）", "type": "number", "min": 2000, "max": 40000, "step": 500, "group": "chat"},
    "chat.temperature": {"label": "问答温度", "type": "number", "min": 0, "max": 1, "step": 0.05, "group": "chat"},
    "chat.disclaimer": {"label": "固定免责声明", "type": "textarea", "group": "chat"},
    "security.audit_queries": {"label": "记录问答原文", "type": "bool", "group": "security"},
}

_cache_lock = threading.Lock()
_cache: dict[str, Any] | None = None
_cache_at = 0.0
_CACHE_TTL = 2.0


def invalidate_settings_cache() -> None:
    global _cache, _cache_at
    with _cache_lock:
        _cache = None
        _cache_at = 0.0


def _db_overrides() -> dict[str, Any]:
    try:
        from . import db  # 延迟导入，避免循环

        return db.get_settings_map()
    except Exception:
        return {}


def get_settings(force: bool = False) -> dict[str, Any]:
    """返回合并后的有效配置（含密钥，仅限后端内部使用）。"""
    global _cache, _cache_at
    now = time.time()
    with _cache_lock:
        if not force and _cache is not None and now - _cache_at < _CACHE_TTL:
            return dict(_cache)
    data = dict(DEFAULTS)
    data.update(_db_overrides())
    # 类型校正
    for key in ("llm.thinking", "security.audit_queries"):
        data[key] = _as_bool(data.get(key))
    for key in ("llm.temperature", "chat.temperature", "retrieval.vector_weight", "retrieval.keyword_weight", "retrieval.min_score"):
        data[key] = _as_float(data.get(key), DEFAULTS[key])
    for key in ("llm.max_tokens", "embedding.dim", "retrieval.top_k", "retrieval.candidates", "chat.max_context_chars"):
        data[key] = _as_int(data.get(key), DEFAULTS[key])
    with _cache_lock:
        _cache = dict(data)
        _cache_at = now
    return data


def public_settings() -> dict[str, Any]:
    s = get_settings()
    out = {}
    for key, value in s.items():
        if key in SECRET_KEYS:
            out[key] = ""
            out[key + ".set"] = bool(value)
        else:
            out[key] = value
    return out


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in {"1", "true", "yes", "on", "y"}


def _as_int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_float(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def resolve_embedding_config(s: dict[str, Any] | None = None) -> dict[str, Any]:
    """决定实际使用的向量方案，返回 provider/base_url/model/key/dim。"""
    s = s or get_settings()
    provider = (s.get("embedding.provider") or "auto").lower()
    base = (s.get("embedding.base_url") or "").strip()
    model = (s.get("embedding.model") or "").strip()
    key = (s.get("embedding.api_key") or "").strip()
    llm_provider = (s.get("llm.provider") or "").lower()
    if provider == "auto":
        if model and (key or base):
            provider = "openai"
        elif llm_provider == "ollama":
            provider = "ollama"
        elif key and model:
            provider = "openai"
        else:
            provider = "hash"
    if provider == "ollama" and not base:
        base = "http://127.0.0.1:11434/v1"
    if provider == "openai" and not base:
        base = "https://api.openai.com/v1"
    if provider != "hash" and not model:
        provider = "hash"
    if provider == "hash":
        return {"provider": "hash", "base_url": "", "model": f"hash-{s.get('embedding.dim', 512)}", "api_key": "", "dim": int(s.get("embedding.dim", 512))}
    return {"provider": provider, "base_url": base.rstrip("/"), "model": model, "api_key": key, "dim": 0}


def llm_mode(s: dict[str, Any] | None = None) -> str:
    """live / demo —— 用于 UI 徽标与 Mock 分支。"""
    s = s or get_settings()
    provider = (s.get("llm.provider") or "deepseek").lower()
    if provider == "mock":
        return "demo"
    if provider in {"deepseek", "openai"} and not (s.get("llm.api_key") or "").strip():
        return "demo"
    return "live"


def model_identity(s: dict[str, Any] | None = None) -> dict[str, Any]:
    s = get_settings() if s is None else s
    mode = llm_mode(s)
    if mode == "demo":
        return {"mode": mode, "demo": True, "provider": "mock", "model": "", "label": "离线演示"}
    provider = (s.get("llm.provider") or "deepseek").lower()
    model = s.get("llm.model") or DEFAULTS["llm.model"]
    names = {"deepseek": "DeepSeek", "openai": "OpenAI 兼容", "ollama": "Ollama"}
    return {"mode": mode, "demo": False, "provider": provider, "model": model,
            "label": f"{names.get(provider, provider)} · {model}"}


def _remote_host(base_url: str) -> bool:
    host = (urlsplit(base_url or "").hostname or "").lower()
    return host not in {"", "127.0.0.1", "localhost", "::1"}


def egress_info(s: dict[str, Any] | None = None) -> dict[str, Any]:
    """提示哪些配置会把文献内容发送到本机之外，便于企业部署做合规判断。"""
    s = get_settings() if s is None else s
    demo = llm_mode(s) == "demo"
    llm_remote = (not demo) and _remote_host(str(s.get("llm.base_url") or ""))
    emb = resolve_embedding_config(s)
    emb_remote = emb["provider"] not in {"hash", "local"} and _remote_host(str(emb["base_url"] or ""))
    return {"llm_remote": llm_remote, "embedding_remote": emb_remote,
            "note": "文献片段会发送到所配置的模型/向量接口；内网合规场景请改用本地 Ollama/vLLM。"}
