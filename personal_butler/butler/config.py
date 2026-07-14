from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


DEFAULT_CONFIG: dict[str, Any] = {
    "timezone": "Asia/Shanghai",
    "database": {
        "path": "data/personal_butler.sqlite3"
    },
    "knowledge": {
        "learning_notes_dir": "data/inbox/learning_notes",
        "finance_records_dir": "data/inbox/finance_records",
        "schedule_records_dir": "data/inbox/schedule_records",
        "processed_dir": "data/processed"
    },
    "news": {
        "enabled": True,
        "lookback_hours": 36,
        "fallback_to_latest": True,
        "fallback_max_age_days": 7,
        "max_items": 12,
        "report_dir": "data/reports",
        "sources": [
            {
                "name": "OpenAI News",
                "url": "https://openai.com/news/rss.xml"
            },
            {
                "name": "Google AI Blog",
                "url": "https://blog.google/technology/ai/rss/"
            },
            {
                "name": "Microsoft Research",
                "url": "https://www.microsoft.com/en-us/research/feed/"
            }
        ]
    },
    "push": {
        "enabled": False,
        "channels": {
            "wecom": {
                "enabled": False,
                "webhook_env": "WECOM_BOT_WEBHOOK"
            },
            "server_chan": {
                "enabled": False,
                "sendkey_env": "SERVER_CHAN_SENDKEY"
            }
        }
    },
    "prompts": {
        "template_dir": "prompts/templates"
    },
    "mobile": {
        "host": "0.0.0.0",
        "port": 8765,
        "access_token_env": "MOBILE_ACCESS_TOKEN"
    },
    "llm": {
        "enabled": False,
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "model": "gpt-4o-mini"
    },
    "khoj": {
        "enabled": False,
        "base_url": "http://127.0.0.1:42110",
        "chat_endpoint": "/api/chat",
        "search_endpoint": "/api/search",
        "content_endpoint": "/api/content",
        "api_token_env": "KHOJ_API_TOKEN",
        "cookie_env": "KHOJ_COOKIE",
        "client": "personal-butler",
        "mode": "default",
        "search_type": "all",
        "results": 7,
        "timeout_seconds": 90,
        "search_timeout_seconds": 45,
        "index_timeout_seconds": 180,
        "create_new": False,
        "conversation_id": ""
    },
    "automation": {
        "daily_run_time": "08:30",
        "task_name_daily": "PersonalButlerDailyAI",
        "task_name_logon": "PersonalButlerLogon"
    }
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def resolve_path(path_value: str | os.PathLike[str]) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    return WORKSPACE_ROOT / path


@dataclass(frozen=True)
class Settings:
    raw: dict[str, Any]
    root: Path = WORKSPACE_ROOT

    def get_path(self, dotted_key: str) -> Path:
        value: Any = self.raw
        for part in dotted_key.split("."):
            value = value[part]
        return resolve_path(str(value))

    @property
    def db_path(self) -> Path:
        return self.get_path("database.path")

    @property
    def report_dir(self) -> Path:
        return self.get_path("news.report_dir")

    @property
    def prompt_template_dir(self) -> Path:
        return self.get_path("prompts.template_dir")


def load_settings(config_path: str | os.PathLike[str] | None = None) -> Settings:
    path = Path(config_path) if config_path else WORKSPACE_ROOT / "config" / "settings.json"
    if path.exists():
        user_config = json.loads(path.read_text(encoding="utf-8-sig"))
    else:
        user_config = {}
    return Settings(_deep_merge(DEFAULT_CONFIG, user_config))


def write_example_config(path: str | os.PathLike[str] | None = None) -> Path:
    target = Path(path) if path else WORKSPACE_ROOT / "config" / "settings.example.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def ensure_runtime_dirs(settings: Settings) -> None:
    paths = [
        settings.db_path.parent,
        settings.report_dir,
        settings.prompt_template_dir,
        settings.get_path("knowledge.learning_notes_dir"),
        settings.get_path("knowledge.finance_records_dir"),
        settings.get_path("knowledge.schedule_records_dir"),
        settings.get_path("knowledge.processed_dir"),
        WORKSPACE_ROOT / "logs",
    ]
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)


def getenv(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value:
        return value.strip()

    env_file = WORKSPACE_ROOT / ".env"
    if not env_file.exists():
        return default

    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        if key.strip() == name:
            return raw_value.strip().strip('"').strip("'")
    return default
