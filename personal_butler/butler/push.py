from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import Settings, WORKSPACE_ROOT, getenv


@dataclass
class PushResult:
    channel: str
    ok: bool
    message: str


def _post_json(url: str, payload: dict[str, Any], timeout: int = 20) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - user supplied webhook.
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _post_form(url: str, payload: dict[str, str], timeout: int = 20) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - user supplied webhook.
        return resp.status, resp.read().decode("utf-8", errors="replace")


def send_wecom_markdown(webhook_url: str, content: str) -> PushResult:
    try:
        status, body = _post_json(
            webhook_url,
            {
                "msgtype": "markdown",
                "markdown": {"content": content[:3900]},
            },
        )
        return PushResult("wecom", 200 <= status < 300, body)
    except Exception as exc:  # noqa: BLE001
        return PushResult("wecom", False, str(exc))


def send_server_chan(sendkey: str, title: str, content: str) -> PushResult:
    try:
        status, body = _post_form(
            f"https://sctapi.ftqq.com/{sendkey}.send",
            {
                "title": title[:80],
                "desp": content,
            },
        )
        return PushResult("server_chan", 200 <= status < 300, body)
    except Exception as exc:  # noqa: BLE001
        return PushResult("server_chan", False, str(exc))


def send_all(settings: Settings, title: str, content: str) -> list[PushResult]:
    push_cfg = settings.raw["push"]
    if not push_cfg.get("enabled", False):
        return [PushResult("push", False, "推送未启用：请在 config/settings.json 中打开 push.enabled")]

    results: list[PushResult] = []
    wecom = push_cfg["channels"]["wecom"]
    if wecom.get("enabled"):
        webhook = getenv(wecom.get("webhook_env", "WECOM_BOT_WEBHOOK"))
        if webhook:
            results.append(send_wecom_markdown(webhook, f"**{title}**\n\n{content}"))
        else:
            results.append(PushResult("wecom", False, "未设置企业微信机器人 Webhook 环境变量"))

    server_chan = push_cfg["channels"]["server_chan"]
    if server_chan.get("enabled"):
        sendkey = getenv(server_chan.get("sendkey_env", "SERVER_CHAN_SENDKEY"))
        if sendkey:
            results.append(send_server_chan(sendkey, title, content))
        else:
            results.append(PushResult("server_chan", False, "未设置 Server 酱 SendKey 环境变量"))

    if not results:
        results.append(PushResult("push", False, "未启用任何推送渠道"))
    return results


def push_diagnostics(settings: Settings) -> dict[str, Any]:
    push_cfg = settings.raw["push"]
    server_chan = push_cfg["channels"]["server_chan"]
    sendkey_env = server_chan.get("sendkey_env", "SERVER_CHAN_SENDKEY")
    sendkey = getenv(sendkey_env)
    aliases = {
        "SERVER_CHAN_SENDKEY": getenv("SERVER_CHAN_SENDKEY"),
        "SERVERCHAN_SENDKEY": getenv("SERVERCHAN_SENDKEY"),
        "SENDKEY": getenv("SENDKEY"),
    }
    env_path = WORKSPACE_ROOT / ".env"
    env_files = [
        {"name": path.name, "path": str(path), "size": path.stat().st_size}
        for path in WORKSPACE_ROOT.glob(".env*")
        if path.is_file()
    ]
    return {
        "push_enabled": bool(push_cfg.get("enabled")),
        "server_chan_enabled": bool(server_chan.get("enabled")),
        "expected_env_name": sendkey_env,
        "sendkey_readable": bool(sendkey),
        "sendkey_length": len(sendkey) if sendkey else 0,
        "common_aliases_readable": {key: bool(value) for key, value in aliases.items()},
        "env_file_expected_path": str(env_path),
        "env_file_exists": env_path.exists(),
        "env_like_files": env_files,
        "hint": "如果 sendkey_readable=false，请在项目根目录 .env 写入 SERVER_CHAN_SENDKEY=SCT..."
    }
