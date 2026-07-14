from __future__ import annotations

import cgi
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import socket
import urllib.parse
import urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .ai_news import run_daily_news
from .config import Settings, WORKSPACE_ROOT, ensure_runtime_dirs, getenv
from .khoj_client import KhojClientError, ask_khoj, get_khoj_files, is_khoj_enabled, khoj_config, search_khoj, sync_file_to_khoj
from .knowledge import import_kind, import_path
from .push import send_all
from .storage import connect, init_db


DOC_TYPE_OPTIONS = {
    "learning_notes": "学习笔记",
    "finance_records": "财务记录",
    "schedule_records": "日程记录",
}

KHOJ_SYNC_EXTENSIONS = {".md", ".markdown", ".txt", ".csv", ".json", ".pdf", ".docx", ".org"}

SESSION_COOKIE = "personal_butler_session"


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def _safe_filename(filename: str) -> str:
    filename = Path(filename or "upload.txt").name
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", filename).strip(". ")
    return filename or "upload.txt"


def _target_dir(settings: Settings, doc_type: str) -> Path:
    mapping = {
        "learning_notes": settings.get_path("knowledge.learning_notes_dir"),
        "finance_records": settings.get_path("knowledge.finance_records_dir"),
        "schedule_records": settings.get_path("knowledge.schedule_records_dir"),
    }
    if doc_type not in mapping:
        raise ValueError(f"不支持的资料类型：{doc_type}")
    return mapping[doc_type]


def _iter_khoj_sync_files(settings: Settings) -> list[Path]:
    files: list[Path] = []
    for key in ("learning_notes_dir", "finance_records_dir", "schedule_records_dir"):
        root = settings.get_path(f"knowledge.{key}")
        if not root.exists():
            continue
        files.extend(
            path
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in KHOJ_SYNC_EXTENSIONS
        )
    return files


def _unique_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    base = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = directory / filename
    index = 1
    while candidate.exists():
        candidate = directory / f"{base}_{index}{suffix}"
        index += 1
    return candidate


def _snippet(content: str, terms: list[str], max_len: int = 220) -> str:
    lowered = content.lower()
    positions = [lowered.find(term.lower()) for term in terms if term and lowered.find(term.lower()) >= 0]
    start = max(min(positions) - 70, 0) if positions else 0
    value = re.sub(r"\s+", " ", content[start : start + max_len]).strip()
    if start > 0:
        value = "…" + value
    if start + max_len < len(content):
        value += "…"
    return value


def _query_terms(query: str) -> list[str]:
    query = query.strip()
    terms: list[str] = []
    if query:
        terms.append(query)
    for keyword in ("简历", "账单", "流水", "微信", "支付", "消费", "岗位", "项目", "技能", "经历", "财务", "日程", "笔记", "知识库"):
        if keyword in query:
            terms.append(keyword)
    terms.extend([term for term in re.split(r"[\s,，。！？?；;：:、/\\|]+", query) if len(term.strip()) >= 2])
    cjk_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", query)
    stop_words = {
        "什么",
        "怎么",
        "有没有",
        "一下",
        "帮我",
        "查询",
        "请问",
        "这个",
        "那个",
        "哪些",
        "如何",
        "可以",
    }
    for chunk in cjk_chunks:
        chunk = chunk.strip()
        if chunk and chunk not in stop_words:
            terms.append(chunk)
        if len(chunk) >= 4:
            # Use overlapping bigrams for Chinese. A question like
            # "请结合简历回答" should produce "简历"; stepping by 2 would miss it.
            for i in range(0, len(chunk) - 1):
                piece = chunk[i : i + 2]
                if piece not in stop_words:
                    terms.append(piece)
    unique: list[str] = []
    for term in terms:
        term = term.strip()
        if term and term not in unique:
            unique.append(term)
    return unique[:24]


def _row_to_search_result(row: Any, terms: list[str]) -> dict[str, Any]:
    content = str(row["content"] or "")
    return {
        "doc_type": row["doc_type"],
        "doc_type_label": DOC_TYPE_OPTIONS.get(row["doc_type"], row["doc_type"]),
        "title": row["title"],
        "source_path": row["source_path"],
        "snippet": _snippet(content, terms),
        "content": content[:4000] + ("..." if len(content) > 4000 else ""),
        "created_at": row["created_at"],
    }


def search_knowledge(settings: Settings, query: str, limit: int = 8) -> list[dict[str, Any]]:
    terms = _query_terms(query)
    if not terms:
        return []

    # First try broad OR matching. This makes Chinese natural-language questions more forgiving.
    where = " OR ".join(["(title LIKE ? OR content LIKE ? OR source_path LIKE ?)"] * len(terms))
    params: list[str] = []
    for term in terms:
        pattern = f"%{term}%"
        params.extend([pattern, pattern, pattern])

    with connect(settings.db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT doc_type, title, source_path, content, created_at
            FROM documents
            WHERE {where}
            ORDER BY created_at DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()

    return [_row_to_search_result(row, terms) for row in rows]


def recent_documents(settings: Settings, limit: int = 10) -> list[dict[str, Any]]:
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            """
            SELECT doc_type, title, source_path, created_at
            FROM documents
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [
        {
            "doc_type": row["doc_type"],
            "doc_type_label": DOC_TYPE_OPTIONS.get(row["doc_type"], row["doc_type"]),
            "title": row["title"],
            "source_path": row["source_path"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]



def _limit(value: str | int | None, default: int = 20, maximum: int = 100) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, maximum))


def _markdown_preview(content: str, max_len: int = 180) -> str:
    text = re.sub(r"```.*?```", " ", content, flags=re.S)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[#>*_\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[:max_len].rstrip() + "?"
    return text


def dashboard_status(settings: Settings) -> dict[str, Any]:
    init_db(settings.db_path)
    with connect(settings.db_path) as conn:
        document_total = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        document_rows = conn.execute("SELECT doc_type, COUNT(*) AS total FROM documents GROUP BY doc_type").fetchall()
        finance_total = conn.execute("SELECT COUNT(*) FROM finance_records").fetchone()[0]
        schedule_total = conn.execute("SELECT COUNT(*) FROM schedule_records").fetchone()[0]
        prompt_total = conn.execute("SELECT COUNT(*) FROM prompts").fetchone()[0]
        digest_total = conn.execute("SELECT COUNT(*) FROM news_digests").fetchone()[0]
        latest_doc = conn.execute(
            "SELECT title, doc_type, created_at FROM documents ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        latest_digest = conn.execute(
            "SELECT id, digest_date, title, created_at FROM news_digests ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

    by_type = {
        row["doc_type"]: {
            "label": DOC_TYPE_OPTIONS.get(row["doc_type"], row["doc_type"]),
            "count": row["total"],
        }
        for row in document_rows
    }
    for doc_type, label in DOC_TYPE_OPTIONS.items():
        by_type.setdefault(doc_type, {"label": label, "count": 0})

    push_cfg = settings.raw.get("push", {})
    push_channels = []
    for name, cfg in push_cfg.get("channels", {}).items():
        env_name = cfg.get("webhook_env") or cfg.get("sendkey_env") or ""
        push_channels.append(
            {
                "name": name,
                "enabled": bool(cfg.get("enabled", False)),
                "env": env_name,
                "configured": bool(getenv(env_name)) if env_name else False,
            }
        )

    llm_cfg = settings.raw.get("llm", {})
    llm_env = llm_cfg.get("api_key_env", "OPENAI_API_KEY")
    khoj_cfg = khoj_config(settings)
    khoj_token_env = khoj_cfg.get("api_token_env", "KHOJ_API_TOKEN")
    khoj_cookie_env = khoj_cfg.get("cookie_env", "KHOJ_COOKIE")
    khoj_files: dict[str, Any] = {"ok": False}
    if is_khoj_enabled(settings):
        try:
            khoj_files = get_khoj_files(settings, truncated=True)
        except Exception as exc:  # noqa: BLE001
            khoj_files = {"ok": False, "message": str(exc)}
    return {
        "ok": True,
        "documents": {
            "total": document_total,
            "by_type": by_type,
            "latest": dict(latest_doc) if latest_doc else None,
        },
        "records": {
            "finance": finance_total,
            "schedule": schedule_total,
            "prompts": prompt_total,
            "news_digests": digest_total,
        },
        "news": {
            "enabled": bool(settings.raw.get("news", {}).get("enabled", False)),
            "sources": len(settings.raw.get("news", {}).get("sources", [])),
            "report_dir": str(settings.report_dir),
            "latest": dict(latest_digest) if latest_digest else None,
        },
        "push": {
            "enabled": bool(push_cfg.get("enabled", False)),
            "channels": push_channels,
        },
        "llm": {
            "enabled": bool(llm_cfg.get("enabled", False)),
            "model": llm_cfg.get("model"),
            "api_key_env": llm_env,
            "configured": bool(getenv(llm_env)),
        },
        "khoj": {
            "enabled": is_khoj_enabled(settings),
            "base_url": khoj_cfg.get("base_url"),
            "mode": khoj_cfg.get("mode", "default"),
            "api_token_env": khoj_token_env,
            "configured": bool(getenv(khoj_token_env)) or bool(getenv(khoj_cookie_env)) or not khoj_token_env,
            "reachable": bool(khoj_files.get("ok")),
            "indexed_files": len(khoj_files.get("files", [])) if isinstance(khoj_files.get("files"), list) else 0,
            "status_message": khoj_files.get("message", ""),
        },
    }


def list_documents_api(settings: Settings, query: str = "", doc_type: str = "", limit: int = 30) -> list[dict[str, Any]]:
    terms = _query_terms(query)
    where_parts: list[str] = []
    params: list[Any] = []

    if doc_type in DOC_TYPE_OPTIONS:
        where_parts.append("doc_type = ?")
        params.append(doc_type)

    if terms:
        where_parts.append("(" + " OR ".join(["(title LIKE ? OR content LIKE ? OR source_path LIKE ?)"] * len(terms)) + ")")
        for term in terms:
            pattern = f"%{term}%"
            params.extend([pattern, pattern, pattern])

    where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT id, doc_type, title, source_path, content, created_at
            FROM documents
            {where_sql}
            ORDER BY created_at DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()

    return [
        {
            "id": row["id"],
            "doc_type": row["doc_type"],
            "doc_type_label": DOC_TYPE_OPTIONS.get(row["doc_type"], row["doc_type"]),
            "title": row["title"],
            "source_path": row["source_path"],
            "snippet": _snippet(row["content"], terms, max_len=260),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def list_reports_api(settings: Settings, limit: int = 20) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, digest_date, title, content, created_at
            FROM news_digests
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    for row in rows:
        reports.append(
            {
                "id": row["id"],
                "file": "",
                "title": row["title"],
                "digest_date": row["digest_date"],
                "created_at": row["created_at"],
                "summary": _markdown_preview(row["content"]),
                "source": "database",
            }
        )

    if settings.report_dir.exists() and len(reports) < limit:
        for file in sorted(settings.report_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
            if file.name in seen_files:
                continue
            try:
                content = file.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                content = file.read_text(errors="ignore")
            title = next((line.lstrip("# ").strip() for line in content.splitlines() if line.strip()), file.stem)
            reports.append(
                {
                    "id": None,
                    "file": file.name,
                    "title": title,
                    "digest_date": file.stem.replace("ai_news_", ""),
                    "created_at": "",
                    "summary": _markdown_preview(content),
                    "source": "file",
                }
            )
            if len(reports) >= limit:
                break
    return reports[:limit]


def get_report_api(settings: Settings, report_id: str = "", filename: str = "") -> dict[str, Any] | None:
    if report_id:
        try:
            numeric_id = int(report_id)
        except ValueError:
            numeric_id = -1
        with connect(settings.db_path) as conn:
            row = conn.execute(
                "SELECT id, digest_date, title, content, created_at FROM news_digests WHERE id = ?",
                (numeric_id,),
            ).fetchone()
        if row:
            return {"id": row["id"], "title": row["title"], "content": row["content"], "created_at": row["created_at"]}

    if filename:
        safe_name = Path(filename).name
        target = settings.report_dir / safe_name
        try:
            target.relative_to(settings.report_dir)
        except ValueError:
            return None
        if target.exists() and target.is_file():
            content = target.read_text(encoding="utf-8-sig")
            title = next((line.lstrip("# ").strip() for line in content.splitlines() if line.strip()), target.stem)
            return {"id": None, "file": target.name, "title": title, "content": content, "created_at": ""}
    return None

def ensure_mobile_access_token(settings: Settings) -> str:
    mobile_cfg = settings.raw.get("mobile", {})
    env_name = mobile_cfg.get("access_token_env", "MOBILE_ACCESS_TOKEN")
    token = getenv(env_name)
    if token:
        return token

    token = secrets.token_urlsafe(18)
    env_file = WORKSPACE_ROOT / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    existing = env_file.read_text(encoding="utf-8-sig") if env_file.exists() else ""
    if existing and not existing.endswith(("\n", "\r\n")):
        existing += "\n"
    env_file.write_text(f"{existing}{env_name}={token}\n", encoding="utf-8")
    return token


def _session_value(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _extract_cookie(headers: Any, name: str) -> str:
    raw_cookie = headers.get("Cookie", "")
    if not raw_cookie:
        return ""
    jar = cookies.SimpleCookie()
    try:
        jar.load(raw_cookie)
    except cookies.CookieError:
        return ""
    morsel = jar.get(name)
    return morsel.value if morsel else ""


def _context_block(index: int, item: dict[str, Any], max_len: int = 3200) -> str:
    body = str(item.get("content") or item.get("snippet") or "").strip()
    if len(body) > max_len:
        body = body[: max_len - 3].rstrip() + "..."
    return (
        f"[资料 {index}] 标题：{item.get('title', '未命名资料')}\n"
        f"类型：{item.get('doc_type_label', item.get('doc_type', '资料'))}\n"
        f"来源：{item.get('source_path', '')}\n"
        f"内容：{body}"
    )


def _is_llm_failure(answer: str | None) -> bool:
    if not answer:
        return True
    return answer.startswith("大模型调用失败")


def _openai_compatible_answer(settings: Settings, query: str, results: list[dict[str, Any]]) -> str | None:
    llm_cfg = settings.raw.get("llm", {})
    if not llm_cfg.get("enabled", False):
        return None
    api_key = getenv(llm_cfg.get("api_key_env", "OPENAI_API_KEY"))
    if not api_key:
        return None

    base_url = str(llm_cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
    model = str(llm_cfg.get("model", "gpt-4o-mini"))
    context_parts: list[str] = []
    context_budget = int(llm_cfg.get("context_max_chars", 18000))
    used_chars = 0
    for index, item in enumerate(results, 1):
        block = _context_block(index, item)
        if context_parts and used_chars + len(block) > context_budget:
            break
        context_parts.append(block)
        used_chars += len(block)
    context = "\n\n".join(context_parts)
    if bool(llm_cfg.get("include_runtime_context", True)):
        try:
            status = dashboard_status(settings)
            push_ready = any(c.get("enabled") and c.get("configured") for c in status["push"].get("channels", []))
            push_label = "\u5df2\u914d\u7f6e" if push_ready else "\u672a\u914d\u7f6e"
            runtime_context = (
                "[\u7cfb\u7edf\u72b6\u6001] \u5f53\u524d\u4e2a\u4eba\u7ba1\u5bb6\u7cfb\u7edf\u5df2\u63a5\u5165 DeepSeek API \u5e76\u542f\u7528\u5927\u6a21\u578b\u95ee\u7b54\u3002"
                f"\u6a21\u578b\uff1a{status['llm'].get('model')}; "
                f"\u77e5\u8bc6\u5e93\u6587\u6863\u6570\uff1a{status['documents'].get('total')}; "
                f"AI\u65e5\u62a5\u6570\uff1a{status['records'].get('news_digests')}; "
                f"\u624b\u673a\u63a8\u9001\uff1a{push_label}\u3002"
                "\u5bc6\u94a5\u5df2\u5b89\u5168\u4fdd\u5b58\u5728\u672c\u5730\u73af\u5883\u6587\u4ef6\u4e2d\uff0c\u4e0d\u80fd\u900f\u9732\u5bc6\u94a5\u5185\u5bb9\u3002"
            )
            context = f"{context}\n\n{runtime_context}" if context else runtime_context
        except Exception:  # noqa: BLE001 - runtime status is optional context.
            pass

    available_context = context or "\u6ca1\u6709\u68c0\u7d22\u5230\u8d44\u6599"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是用户的私人管家。回答时优先使用“可用资料”中的内容；"
                    "只要资料里出现相关事实，就必须结合这些事实回答，不要声称用户没有上传或没有提供。"
                    "如果资料不足，可以用通用知识补充，但要把“资料依据”和“通用判断”分开说明。"
                    "如果可用资料为空或只有系统状态，而问题要求结合用户的简历、账单、知识库或个人资料，"
                    "必须说明没有检索到对应资料，不能编造具体姓名、项目、公司、金额、经历或技能。"
                    "回答要直接、具体、中文表达自然。不要透露任何密钥、token 或隐藏配置值。"
                ),
            },
            {"role": "user", "content": f"\u95ee\u9898\uff1a{query}\n\n\u53ef\u7528\u8d44\u6599\uff1a\n{available_context}"},
        ],
        "temperature": float(llm_cfg.get("temperature", 0.2)),
        "max_tokens": int(llm_cfg.get("max_tokens", 1600)),
    }
    thinking_cfg = llm_cfg.get("thinking")
    if isinstance(thinking_cfg, dict):
        payload["thinking"] = thinking_cfg
    reasoning_effort = llm_cfg.get("reasoning_effort")
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:  # noqa: S310 - configured user endpoint.
            data = json.loads(response.read().decode("utf-8"))
        message = data["choices"][0]["message"]
        return str(message.get("content") or "").strip()
    except Exception as exc:  # noqa: BLE001
        return f"\u5927\u6a21\u578b\u8c03\u7528\u5931\u8d25\uff0c\u5df2\u56de\u9000\u5230\u672c\u5730\u68c0\u7d22\u6458\u8981\u3002\u539f\u56e0\uff1a{exc}"


def build_answer(settings: Settings, query: str) -> dict[str, Any]:
    """Answer with Khoj search first, then fall back to the existing local/LLM path."""
    khoj_error: str | None = None
    if is_khoj_enabled(settings):
        try:
            khoj_sources = search_khoj(settings, query)
            if khoj_sources:
                llm_answer = _openai_compatible_answer(settings, query, khoj_sources)
                if not _is_llm_failure(llm_answer):
                    return {
                        "answer": llm_answer,
                        "mode": "khoj_search_rag",
                        "sources": khoj_sources,
                    }
                return {
                    "answer": "我在 Khoj 里找到了相关资料，但大模型整理答案失败。你可以先查看下方来源，或稍后再问一次。",
                    "mode": "khoj_search",
                    "sources": khoj_sources,
                }
        except KhojClientError as exc:
            khoj_error = str(exc)

    results = search_knowledge(settings, query)
    fallback = build_local_answer(settings, query, results)
    if khoj_error:
        fallback["mode"] = f"{fallback.get('mode', 'local')}_fallback"
        fallback["khoj_error"] = khoj_error
    return fallback


def build_local_answer(settings: Settings, query: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    llm_answer = _openai_compatible_answer(settings, query, results)
    if not _is_llm_failure(llm_answer):
        return {"answer": llm_answer, "mode": "llm", "sources": results}

    if not results:
        answer = (
            "我还没有在知识库里找到相关内容。\n\n"
            "你可以：\n"
            "1. 换一个更具体的关键词再问；\n"
            "2. 先在“上传”里补充相关文件；\n"
            "3. 如果是财务或日程，尽量上传 CSV/JSON。"
        )
        if llm_answer:
            answer = f"{llm_answer}\n\n{answer}"
        return {"answer": answer, "mode": "local", "sources": []}

    lines = [
        "我在知识库里找到了这些相关内容：",
        "",
    ]
    for index, item in enumerate(results[:5], 1):
        lines.append(f"{index}. {item['title']}（{item['doc_type_label']}）")
        lines.append(f"   {item['snippet']}")
    lines.extend(
        [
            "",
            "当前回答是本地检索摘要版。接入 DeepSeek / OpenAI 后，我可以把这些资料整理成更自然的问答回复。",
        ]
    )
    if llm_answer:
        lines.insert(0, llm_answer)
        lines.insert(1, "")
    return {"answer": "\n".join(lines), "mode": "local", "sources": results}


def _login_page(error: str = "") -> str:
    error_html = f'<div class="error">{html.escape(error)}</div>' if error else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>个人管家登录</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: linear-gradient(135deg,#0f172a,#2563eb); color: #111827; }}
    .card {{ width: min(92vw, 420px); background: white; border-radius: 22px; padding: 24px; box-shadow: 0 20px 50px rgba(0,0,0,.22); }}
    h1 {{ margin: 0 0 10px; font-size: 24px; }}
    p {{ color: #6b7280; }}
    input, button {{ width: 100%; box-sizing: border-box; padding: 14px; margin: 8px 0; border-radius: 12px; font-size: 16px; }}
    input {{ border: 1px solid #d1d5db; }}
    button {{ border: 0; background: #2563eb; color: white; font-weight: 700; }}
    .error {{ background: #fef2f2; color: #991b1b; padding: 10px; border-radius: 10px; margin-bottom: 10px; }}
  </style>
</head>
<body>
  <form class="card" method="post" action="/login">
    <h1>个人管家</h1>
    <p>请输入手机访问口令。口令保存在项目根目录的 <code>.env</code> 文件中。</p>
    {error_html}
    <input name="token" type="password" placeholder="访问口令" autocomplete="current-password" required autofocus>
    <button type="submit">进入</button>
  </form>
</body>
</html>"""


def _app_page(settings: Settings) -> str:
    options = "\n".join(
        f'<option value="{html.escape(value)}">{html.escape(label)}</option>' for value, label in DOC_TYPE_OPTIONS.items()
    )
    page = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#0f172a">
  <link rel="manifest" href="/manifest.json">
  <title>个人管家</title>
  <style>
    :root { color-scheme: light; --blue:#2563eb; --dark:#0f172a; --muted:#6b7280; --card:#ffffff; --bg:#f3f4f6; }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: #111827; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    header { position: sticky; top: 0; z-index: 3; background: rgba(15,23,42,.96); color: white; padding: 14px 16px; display: flex; justify-content: space-between; align-items: center; box-shadow: 0 6px 18px rgba(15,23,42,.18); }
    header h1 { margin: 0; font-size: 19px; }
    header a { color: #bfdbfe; text-decoration: none; font-size: 14px; }
    main { max-width: 980px; margin: 0 auto; padding: 12px; padding-bottom: 96px; }
    .tabs { display: grid; grid-template-columns: repeat(5,1fr); gap: 7px; margin: 10px 0; position: sticky; top: 51px; z-index: 2; background: var(--bg); padding: 8px 0; }
    .tab { border: 0; border-radius: 999px; padding: 10px 4px; background: white; color: #374151; font-weight: 800; font-size: 14px; box-shadow: 0 2px 8px rgba(15,23,42,.05); }
    .tab.active { background: var(--blue); color: white; }
    section { display: none; background: white; border-radius: 18px; padding: 16px; margin: 12px 0; box-shadow: 0 8px 24px rgba(15,23,42,.06); }
    section.active { display: block; }
    h2 { margin: 4px 0 12px; font-size: 20px; }
    h3 { margin: 12px 0 6px; }
    input, select, textarea, button { width: 100%; border-radius: 12px; padding: 12px; font-size: 16px; margin: 8px 0; border: 1px solid #d1d5db; }
    button.primary { background: var(--blue); color: white; border: 0; font-weight: 800; }
    button.secondary { background: #eef2ff; color: #1e40af; border: 0; font-weight: 800; }
    button.danger { background: #fef2f2; color: #991b1b; border: 0; font-weight: 800; }
    .tip, .meta { color: var(--muted); font-size: 14px; line-height: 1.6; }
    .grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px; }
    .stat { border-radius: 16px; padding: 14px; background: #f8fafc; border: 1px solid #e5e7eb; }
    .stat b { display:block; font-size: 24px; margin-bottom: 4px; }
    .ok { color: #047857; }
    .bad { color: #b91c1c; }
    .chat { min-height: 46vh; max-height: 60vh; overflow:auto; display: flex; flex-direction: column; gap: 10px; padding-right: 2px; }
    .bubble { max-width: 92%; padding: 12px 14px; border-radius: 16px; white-space: pre-wrap; line-height: 1.55; }
    .user { align-self: flex-end; background: var(--blue); color: white; border-bottom-right-radius: 4px; }
    .bot { align-self: flex-start; background: #eef2ff; color: #111827; border-bottom-left-radius: 4px; }
    .source { margin-top: 8px; padding: 8px; background: rgba(255,255,255,.7); border-radius: 10px; font-size: 13px; color: #4b5563; }
    .row { display: flex; gap: 8px; align-items: stretch; }
    .row textarea, .row input, .row select { flex: 1; }
    .row button { width: 96px; }
    .list { display: grid; gap: 10px; }
    .item { padding: 12px; border: 1px solid #e5e7eb; border-radius: 14px; background:#fff; }
    .item b { display:block; margin-bottom: 4px; }
    .pre { white-space: pre-wrap; background:#0f172a; color:#e5e7eb; border-radius: 14px; padding: 12px; max-height: 50vh; overflow:auto; line-height:1.55; }
    .actions { display:grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px; }
    @media (max-width: 560px) { .tabs { grid-template-columns: repeat(5,1fr); gap:5px; } .tab { font-size: 12px; padding:9px 2px; } .grid,.actions { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <header><h1>个人管家</h1><a href="/logout">退出</a></header>
  <main>
    <div class="tabs">
      <button class="tab active" data-target="dashboard">控制台</button>
      <button class="tab" data-target="chat">问答</button>
      <button class="tab" data-target="upload">上传</button>
      <button class="tab" data-target="knowledge">资料</button>
      <button class="tab" data-target="reports">日报</button>
    </div>

    <section id="dashboard" class="active">
      <h2>系统控制台</h2>
      <div id="statusCards" class="grid"></div>
      <h3>一键任务</h3>
      <div class="actions">
        <button class="secondary" data-action="import">同步知识库</button>
        <button class="secondary" data-action="news">生成 AI 日报</button>
        <button class="primary" data-action="newsPush">生成并推送日报</button>
        <button class="secondary" data-action="pushTest">测试手机推送</button>
        <button class="secondary" data-action="khojTest">测试 Khoj 问答</button>
      </div>
      <p id="actionStatus" class="tip">任务运行时请保持电脑和网页服务开启。</p>
    </section>

    <section id="chat">
      <h2>知识库问答</h2>
      <div id="chatBox" class="chat">
        <div class="bubble bot">你好，我是你的个人管家。你可以问：最近上传了什么？预算相关记录？明天有什么安排？</div>
      </div>
      <form id="askForm" class="row">
        <textarea id="query" rows="2" placeholder="输入问题…" required></textarea>
        <button class="primary" type="submit">发送</button>
      </form>
      <p class="tip">当前支持知识库检索式问答；配置大模型后会自动升级为自然语言总结回答。</p>
    </section>

    <section id="upload">
      <h2>上传到知识库</h2>
      <form id="uploadForm">
        <select name="doc_type">__DOC_TYPE_OPTIONS__</select>
        <input type="file" name="file" required>
        <button class="primary" type="submit">上传并导入</button>
      </form>
      <p id="uploadStatus" class="tip">支持 md、txt、csv、json。财务和日程建议用 CSV/JSON。</p>
    </section>

    <section id="knowledge">
      <h2>知识库资料</h2>
      <form id="docSearch">
        <select id="docType"><option value="">全部类型</option>__DOC_TYPE_OPTIONS__</select>
        <input id="docQuery" placeholder="搜索关键词，例如 预算 / 会议 / RAG">
        <button class="primary" type="submit">搜索资料</button>
      </form>
      <div id="docList" class="list"></div>
    </section>

    <section id="reports">
      <h2>每日 AI 资讯摘要</h2>
      <div id="reportList" class="list"></div>
      <h3>报告内容</h3>
      <div id="reportContent" class="pre">选择一篇报告查看内容。</div>
    </section>
  </main>
  <script>
    if ('serviceWorker' in navigator) { navigator.serviceWorker.register('/sw.js').catch(() => {}); }
    const $ = (id) => document.getElementById(id);
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }
    function setText(id, text) { $(id).textContent = text; }
    async function getJson(url) {
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
      return data;
    }
    async function postJson(url, body = {}) {
      const res = await fetch(url, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
      const data = await res.json();
      if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
      return data;
    }
    document.querySelectorAll('.tab').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('section').forEach(s => s.classList.remove('active'));
        btn.classList.add('active');
        $(btn.dataset.target).classList.add('active');
        if (btn.dataset.target === 'dashboard') loadDashboard();
        if (btn.dataset.target === 'knowledge') loadDocs();
        if (btn.dataset.target === 'reports') loadReports();
      });
    });

    async function loadDashboard() {
      try {
        const data = await getJson('/api/status');
        const docs = data.documents.by_type || {};
        const pushConfigured = (data.push.channels || []).some(c => c.enabled && c.configured);
        const khojReady = data.khoj && data.khoj.enabled && data.khoj.reachable;
        $('statusCards').innerHTML = `
          <div class="stat"><b>${data.documents.total}</b><span>知识库文档</span><div class="meta">学习 ${docs.learning_notes?.count || 0} / 财务 ${docs.finance_records?.count || 0} / 日程 ${docs.schedule_records?.count || 0}</div></div>
          <div class="stat"><b>${data.records.news_digests}</b><span>AI 日报</span><div class="meta">RSS 源 ${data.news.sources} 个</div></div>
          <div class="stat"><b>${data.records.finance}</b><span>财务明细</span><div class="meta">日程 ${data.records.schedule} 条，Prompt ${data.records.prompts} 个</div></div>
          <div class="stat"><b class="${pushConfigured ? 'ok':'bad'}">${pushConfigured ? '可用':'待配置'}</b><span>手机推送</span><div class="meta">大模型：${data.llm.enabled && data.llm.configured ? '已启用' : '未启用'}</div></div>
          <div class="stat"><b class="${khojReady ? 'ok':'bad'}">${khojReady ? '可访问':'不可访问'}</b><span>Khoj 问答</span><div class="meta">已索引 ${data.khoj?.indexed_files || 0} 个文件 · ${escapeHtml(data.khoj?.mode || 'default')}</div></div>
        `;
      } catch (err) {
        $('statusCards').innerHTML = `<div class="item bad">状态读取失败：${escapeHtml(err.message)}</div>`;
      }
    }

    async function runAction(action) {
      const map = {
        import: ['正在同步知识库…', '/api/import-all', {}],
        news: ['正在生成 AI 日报…', '/api/news', {send:false}],
        newsPush: ['正在生成并推送 AI 日报…', '/api/news', {send:true}],
        pushTest: ['正在发送测试推送…', '/api/push-test', {}],
        khojTest: ['正在测试 Khoj 问答…', '/api/khoj-test', {}],
      };
      const [loading, url, body] = map[action];
      setText('actionStatus', loading);
      try {
        const data = await postJson(url, body);
        setText('actionStatus', data.message || '任务完成');
        await loadDashboard();
        if (action.startsWith('news')) await loadReports();
      } catch (err) {
        setText('actionStatus', '任务失败：' + err.message);
      }
    }
    document.querySelectorAll('[data-action]').forEach(btn => btn.addEventListener('click', () => runAction(btn.dataset.action)));

    const chatBox = $('chatBox');
    function addBubble(text, cls, sources) {
      const div = document.createElement('div');
      div.className = 'bubble ' + cls;
      div.textContent = text;
      if (sources && sources.length) {
        sources.slice(0, 3).forEach((src, idx) => {
          const item = document.createElement('div');
          item.className = 'source';
          item.textContent = (idx + 1) + '. ' + src.title + ' · ' + src.doc_type_label;
          div.appendChild(item);
        });
      }
      chatBox.appendChild(div);
      chatBox.scrollTop = chatBox.scrollHeight;
    }
    $('askForm').addEventListener('submit', async (event) => {
      event.preventDefault();
      const input = $('query');
      const query = input.value.trim();
      if (!query) return;
      input.value = '';
      addBubble(query, 'user');
      addBubble('正在查询知识库…', 'bot');
      const pending = chatBox.lastChild;
      try {
        const data = await postJson('/api/ask', {query});
        pending.remove();
        addBubble(data.answer || '没有回答。', 'bot', data.sources || []);
      } catch (err) {
        pending.textContent = '请求失败：' + err.message;
      }
    });

    $('uploadForm').addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      setText('uploadStatus', '正在上传并导入…');
      try {
        const res = await fetch('/api/upload', { method: 'POST', body: new FormData(form) });
        const data = await res.json();
        if (!res.ok || data.ok === false) throw new Error(data.error || data.message || '上传失败');
        setText('uploadStatus', data.message || '上传完成');
        form.reset();
        await loadDashboard();
        await loadDocs();
      } catch (err) {
        setText('uploadStatus', '上传失败：' + err.message);
      }
    });

    async function loadDocs() {
      const type = encodeURIComponent($('docType').value || '');
      const query = encodeURIComponent($('docQuery').value || '');
      try {
        const data = await getJson(`/api/documents?type=${type}&query=${query}&limit=50`);
        if (!data.items.length) {
          $('docList').innerHTML = '<div class="item tip">没有找到资料。</div>';
          return;
        }
        $('docList').innerHTML = data.items.map(item => `
          <div class="item">
            <b>${escapeHtml(item.title)}</b>
            <div class="meta">${escapeHtml(item.doc_type_label)} · ${escapeHtml(item.created_at || '')}</div>
            <div>${escapeHtml(item.snippet || '')}</div>
          </div>
        `).join('');
      } catch (err) {
        $('docList').innerHTML = `<div class="item bad">读取失败：${escapeHtml(err.message)}</div>`;
      }
    }
    $('docSearch').addEventListener('submit', event => { event.preventDefault(); loadDocs(); });

    async function loadReports() {
      try {
        const data = await getJson('/api/reports?limit=30');
        if (!data.items.length) {
          $('reportList').innerHTML = '<div class="item tip">还没有日报。可以在控制台点击“生成 AI 日报”。</div>';
          return;
        }
        $('reportList').innerHTML = data.items.map(item => `
          <div class="item">
            <b>${escapeHtml(item.title)}</b>
            <div class="meta">${escapeHtml(item.digest_date || '')} · ${escapeHtml(item.source || '')}</div>
            <div>${escapeHtml(item.summary || '')}</div>
            <button class="secondary" onclick="openReport('${item.id || ''}', '${escapeHtml(item.file || '')}')">查看</button>
          </div>
        `).join('');
      } catch (err) {
        $('reportList').innerHTML = `<div class="item bad">读取失败：${escapeHtml(err.message)}</div>`;
      }
    }
    window.openReport = async function(id, file) {
      const query = id ? `id=${encodeURIComponent(id)}` : `file=${encodeURIComponent(file)}`;
      try {
        const data = await getJson('/api/report?' + query);
        $('reportContent').textContent = data.content || '没有内容';
      } catch (err) {
        $('reportContent').textContent = '读取失败：' + err.message;
      }
    }

    loadDashboard();
    loadDocs();
    loadReports();
  </script>
</body>
</html>"""
    return page.replace("__DOC_TYPE_OPTIONS__", options)

def _manifest() -> dict[str, Any]:
    return {
        "name": "个人管家",
        "short_name": "个人管家",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f3f4f6",
        "theme_color": "#0f172a",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    }


def _service_worker() -> str:
    return """
const CACHE_NAME = 'personal-butler-v3-deepseek';
self.addEventListener('install', event => {
  self.skipWaiting();
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(['/manifest.json', '/icon.svg'])));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  event.respondWith(fetch(event.request).catch(() => caches.match(event.request)));
});
"""


def _icon_svg() -> str:
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
<rect width="512" height="512" rx="112" fill="#0f172a"/>
<circle cx="256" cy="190" r="82" fill="#60a5fa"/>
<path d="M128 392c28-74 84-112 128-112s100 38 128 112" fill="#bfdbfe"/>
<path d="M180 178h152" stroke="#0f172a" stroke-width="22" stroke-linecap="round"/>
<circle cx="214" cy="200" r="14" fill="#0f172a"/>
<circle cx="298" cy="200" r="14" fill="#0f172a"/>
</svg>"""


class MobileButlerHandler(BaseHTTPRequestHandler):
    settings: Settings
    access_token: str

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def _is_authed(self) -> bool:
        expected = _session_value(self.access_token)
        actual = _extract_cookie(self.headers, SESSION_COOKIE)
        return bool(actual) and hmac.compare_digest(actual, expected)

    def _require_auth(self) -> bool:
        path = urllib.parse.urlparse(self.path).path
        public_paths = {"/login", "/health", "/manifest.json", "/sw.js", "/icon.svg"}
        if path in public_paths:
            return True
        if self._is_authed():
            return True
        if path.startswith("/api/"):
            self._send(401, _json_bytes({"ok": False, "error": "未登录"}), "application/json; charset=utf-8")
        else:
            self._redirect("/login")
        return False

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if not self._require_auth():
            return
        if path == "/health":
            self._send(200, _json_bytes({"ok": True, "service": "personal-butler-mobile"}), "application/json; charset=utf-8")
        elif path == "/login":
            self._send(200, _login_page().encode("utf-8"))
        elif path == "/logout":
            self.send_response(302)
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax")
            self.send_header("Location", "/login")
            self.end_headers()
        elif path == "/manifest.json":
            self._send(200, _json_bytes(_manifest()), "application/manifest+json; charset=utf-8")
        elif path == "/sw.js":
            self._send(200, _service_worker().encode("utf-8"), "application/javascript; charset=utf-8")
        elif path == "/icon.svg":
            self._send(200, _icon_svg().encode("utf-8"), "image/svg+xml; charset=utf-8")
        elif path == "/api/status":
            self._send(200, _json_bytes(dashboard_status(self.settings)), "application/json; charset=utf-8")
        elif path == "/api/documents":
            items = list_documents_api(
                self.settings,
                query=(query.get("query") or [""])[0],
                doc_type=(query.get("type") or [""])[0],
                limit=_limit((query.get("limit") or [30])[0], default=30, maximum=100),
            )
            self._send(200, _json_bytes({"ok": True, "items": items}), "application/json; charset=utf-8")
        elif path == "/api/reports":
            items = list_reports_api(
                self.settings,
                limit=_limit((query.get("limit") or [20])[0], default=20, maximum=100),
            )
            self._send(200, _json_bytes({"ok": True, "items": items}), "application/json; charset=utf-8")
        elif path == "/api/report":
            item = get_report_api(
                self.settings,
                report_id=(query.get("id") or [""])[0],
                filename=(query.get("file") or [""])[0],
            )
            if item:
                self._send(200, _json_bytes({"ok": True, **item}), "application/json; charset=utf-8")
            else:
                self._send(404, _json_bytes({"ok": False, "error": "报告不存在"}), "application/json; charset=utf-8")
        elif path == "/":
            self._send(200, _app_page(self.settings).encode("utf-8"))
        else:
            self._send(404, "页面不存在".encode("utf-8"))

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = urllib.parse.urlparse(self.path).path
        if path == "/login":
            self._handle_login()
            return
        if not self._require_auth():
            return
        if path == "/api/upload":
            self._handle_api_upload()
        elif path == "/api/ask":
            self._handle_api_ask()
        elif path == "/api/import-all":
            self._handle_api_import_all()
        elif path == "/api/news":
            self._handle_api_news()
        elif path == "/api/push-test":
            self._handle_api_push_test()
        elif path == "/api/llm-test":
            self._handle_api_llm_test()
        elif path == "/api/khoj-test":
            self._handle_api_khoj_test()
        elif path == "/upload":
            self._handle_legacy_upload()
        elif path == "/ask":
            self._handle_legacy_ask()
        else:
            self._send(404, "接口不存在".encode("utf-8"))

    def _handle_login(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        token = urllib.parse.parse_qs(body).get("token", [""])[0].strip()
        if not hmac.compare_digest(token, self.access_token):
            self._send(403, _login_page("访问口令不正确。").encode("utf-8"))
            return
        self.send_response(302)
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}={_session_value(self.access_token)}; Path=/; HttpOnly; SameSite=Lax")
        self.send_header("Location", "/")
        self.end_headers()

    def _save_uploaded_file(self) -> dict[str, Any]:
        form = cgi.FieldStorage(
            fp=self.rfile,
            headers=self.headers,
            environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            },
        )
        doc_type = str(form.getfirst("doc_type", "learning_notes"))
        file_item = form["file"] if "file" in form else None
        if file_item is None or not getattr(file_item, "filename", ""):
            raise ValueError("没有选择文件。")

        target = _unique_path(_target_dir(self.settings, doc_type), _safe_filename(file_item.filename))
        target.write_bytes(file_item.file.read())
        stats = import_path(self.settings, doc_type, target)
        khoj_sync = sync_file_to_khoj(self.settings, target)
        message = (
            f"上传成功：{target.name}；导入文档 {stats.imported_documents} 个，"
            f"财务记录 {stats.finance_records} 条，日程记录 {stats.schedule_records} 条。"
        )
        if khoj_sync.get("ok"):
            message += " 已同步到 Khoj。"
        elif is_khoj_enabled(self.settings):
            message += " Khoj 同步失败：" + str(khoj_sync.get("message", "未知错误"))
        if stats.errors:
            message += " 部分错误：" + "；".join(stats.errors[:2])
        return {
            "ok": not bool(stats.errors),
            "message": message,
            "path": str(target),
            "stats": stats.__dict__,
            "khoj": khoj_sync,
        }

    def _read_json_payload(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        if not raw.strip():
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return {key: values[0] if values else "" for key, values in urllib.parse.parse_qs(raw).items()}
        return payload if isinstance(payload, dict) else {}

    def _handle_api_import_all(self) -> None:
        try:
            stats = import_kind(self.settings, "all")
            khoj_results: list[dict[str, Any]] = []
            if is_khoj_enabled(self.settings):
                for path in _iter_khoj_sync_files(self.settings):
                    khoj_results.append(sync_file_to_khoj(self.settings, path))
            message = (
                f"知识库同步完成：扫描 {stats.scanned} 个文件，新增 {stats.imported_documents} 篇文档，"
                f"财务记录 {stats.finance_records} 条，日程记录 {stats.schedule_records} 条。"
            )
            if khoj_results:
                ok_count = sum(1 for item in khoj_results if item.get("ok"))
                message += f" Khoj 同步 {ok_count}/{len(khoj_results)} 个文件。"
            if stats.skipped_duplicates:
                message += f" 跳过重复 {stats.skipped_duplicates} 个。"
            if stats.errors:
                message += " 部分错误：" + "；".join(stats.errors[:3])
            self._send(
                200,
                _json_bytes(
                    {
                        "ok": not bool(stats.errors),
                        "message": message,
                        "stats": stats.__dict__,
                        "khoj": khoj_results,
                    }
                ),
                "application/json; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._send(500, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_api_news(self) -> None:
        payload = self._read_json_payload()
        send = bool(payload.get("send", False))
        try:
            path, results = run_daily_news(self.settings, send=send)
            push_results = [result.__dict__ for result in results]
            if send and push_results:
                push_text = "；".join([f"{item['channel']}: {'成功' if item['ok'] else item['message']}" for item in push_results])
                message = f"AI 日报已生成并尝试推送：{Path(path).name}。{push_text}"
            else:
                message = f"AI 日报已生成：{Path(path).name}"
            self._send(
                200,
                _json_bytes({"ok": True, "message": message, "report": str(path), "push": push_results}),
                "application/json; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._send(500, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_api_push_test(self) -> None:
        try:
            results = send_all(self.settings, "个人管家测试推送", "如果你收到这条消息，说明手机推送已接通。")
            payload = [result.__dict__ for result in results]
            ok = all(result.ok for result in results)
            message = "测试推送发送成功。" if ok else "测试推送未完全成功：" + "；".join(result.message for result in results)
            self._send(
                200 if ok else 400,
                _json_bytes({"ok": ok, "message": message, "push": payload}),
                "application/json; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._send(500, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_api_upload(self) -> None:
        try:
            data = self._save_uploaded_file()
            self._send(200, _json_bytes(data), "application/json; charset=utf-8")
        except Exception as exc:  # noqa: BLE001
            self._send(400, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_api_ask(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = urllib.parse.parse_qs(raw)
        query = payload.get("query", "")
        if isinstance(query, list):
            query = query[0] if query else ""
        query = str(query).strip()
        answer = build_answer(self.settings, query)
        self._send(200, _json_bytes({"ok": True, "query": query, **answer}), "application/json; charset=utf-8")

    def _handle_api_llm_test(self) -> None:
        try:
            query = "\u8bf7\u56de\u7b54\uff1a\u6211\u7684\u4e2a\u4eba\u7ba1\u5bb6\u73b0\u5728\u662f\u5426\u5df2\u7ecf\u63a5\u5165 DeepSeek\uff1f\u5f53\u524d\u6a21\u578b\u662f\u4ec0\u4e48\uff1f"
            answer = build_local_answer(self.settings, query, [])
            ok = answer.get("mode") == "llm" and bool(answer.get("answer"))
            if ok:
                message = "DeepSeek \u6d4b\u8bd5\u6210\u529f\uff1a" + str(answer.get("answer", ""))[:220]
            else:
                message = "DeepSeek \u6d4b\u8bd5\u672a\u901a\u8fc7\uff0c\u5f53\u524d\u4ecd\u662f\u672c\u5730\u6a21\u5f0f\u3002"
            self._send(
                200 if ok else 500,
                _json_bytes({"ok": ok, "message": message, **answer}),
                "application/json; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._send(500, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_api_khoj_test(self) -> None:
        try:
            query = "简历"
            sources = search_khoj(self.settings, query)
            file_status = get_khoj_files(self.settings, truncated=True)
            indexed_files = len(file_status.get("files", [])) if isinstance(file_status.get("files"), list) else 0
            self._send(
                200,
                _json_bytes(
                    {
                        "ok": True,
                        "message": f"已成功连接 Khoj 搜索接口。Khoj 已索引 {indexed_files} 个文件，本次测试命中 {len(sources)} 条资料。",
                        "answer": "Khoj 搜索链路可用，个人管家会优先用 Khoj 检索资料，再交给 DeepSeek 整理答案。",
                        "sources": sources,
                    }
                ),
                "application/json; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._send(500, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")

    def _handle_legacy_upload(self) -> None:
        data = self._save_uploaded_file()
        self._send(200, _app_page(self.settings).replace("</main>", f"<p>{html.escape(data['message'])}</p></main>").encode("utf-8"))

    def _handle_legacy_ask(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        query = urllib.parse.parse_qs(body).get("query", [""])[0].strip()
        answer = build_answer(self.settings, query)
        self._send(200, _json_bytes({"ok": True, "query": query, **answer}), "application/json; charset=utf-8")

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        print(f"[mobile] {self.address_string()} - {format % args}")


def get_lan_hint() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


def create_server(settings: Settings, host: str, port: int, access_token: str | None = None) -> ThreadingHTTPServer:
    ensure_runtime_dirs(settings)
    init_db(settings.db_path)
    token = access_token or ensure_mobile_access_token(settings)

    class Handler(MobileButlerHandler):
        pass

    Handler.settings = settings
    Handler.access_token = token
    return ThreadingHTTPServer((host, port), Handler)


def serve_mobile(settings: Settings, host: str = "0.0.0.0", port: int = 8765) -> None:
    token = ensure_mobile_access_token(settings)
    server = create_server(settings, host, port, access_token=token)
    lan_ip = get_lan_hint()
    env_name = settings.raw.get("mobile", {}).get("access_token_env", "MOBILE_ACCESS_TOKEN")
    print("手机 Web App 已启动：")
    print(f"- 本机访问：http://127.0.0.1:{port}/")
    print(f"- 手机访问：http://{lan_ip}:{port}/")
    print(f"- 访问口令保存在 .env 的 {env_name}=... 中")
    print("出门在外访问请参考 docs/REMOTE_ACCESS.md。按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n手机 Web App 已停止。")
    finally:
        server.server_close()

