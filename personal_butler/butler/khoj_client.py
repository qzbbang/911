from __future__ import annotations

import json
import mimetypes
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings, getenv


class KhojClientError(RuntimeError):
    """Raised when the configured Khoj service cannot provide an answer."""


@dataclass(frozen=True)
class KhojAnswer:
    answer: str
    sources: list[dict[str, Any]]
    conversation_id: str | None = None
    raw: dict[str, Any] | None = None


def khoj_config(settings: Settings) -> dict[str, Any]:
    return settings.raw.get("khoj", {}) or {}


def is_khoj_enabled(settings: Settings) -> bool:
    cfg = khoj_config(settings)
    return bool(cfg.get("enabled", False)) and bool(str(cfg.get("base_url", "")).strip())


def _build_query(query: str, mode: str) -> str:
    mode = (mode or "default").strip().lower()
    if not mode or mode == "default":
        return query
    if query.lstrip().startswith("/"):
        return query
    return f"/{mode} {query}"


def _headers(settings: Settings, content_type: str = "application/json; charset=utf-8") -> dict[str, str]:
    cfg = khoj_config(settings)
    headers = {"Content-Type": content_type}

    token_env = str(cfg.get("api_token_env", "KHOJ_API_TOKEN") or "").strip()
    token = getenv(token_env) if token_env else ""
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # Useful when testing with a browser session cookie instead of an API token.
    cookie_env = str(cfg.get("cookie_env", "KHOJ_COOKIE") or "").strip()
    cookie_value = getenv(cookie_env) if cookie_env else ""
    if cookie_value:
        headers["Cookie"] = cookie_value

    return headers


def _base_url(settings: Settings) -> str:
    return str(khoj_config(settings).get("base_url", "http://127.0.0.1:42110")).rstrip("/")


def _client_name(settings: Settings) -> str:
    return str(khoj_config(settings).get("client", "personal-butler"))


def _guess_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".md", ".markdown"}:
        return "text/markdown; charset=utf-8"
    if suffix in {".org"}:
        return "text/org; charset=utf-8"
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    guessed = mimetypes.guess_type(path.name)[0]
    if guessed and guessed.startswith("text/"):
        return f"{guessed}; charset=utf-8"
    return guessed or "text/plain; charset=utf-8"


def _file_payload_bytes(path: Path) -> bytes:
    suffix = path.suffix.lower()
    binary_suffixes = {".pdf", ".docx", ".jpg", ".jpeg", ".png", ".webp"}
    if suffix in binary_suffixes:
        return path.read_bytes()

    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding).encode("utf-8")
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore").encode("utf-8")


def _multipart_file_body(field_name: str, path: Path, boundary: str) -> bytes:
    filename = path.name
    mime_type = _guess_mime_type(path)
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8")
    footer = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return header + _file_payload_bytes(path) + footer


def _format_source(item: dict[str, Any], index: int) -> dict[str, Any]:
    compiled = str(item.get("compiled") or item.get("entry") or item.get("raw") or "").strip()
    file_name = str(item.get("file") or item.get("uri") or item.get("source") or "Khoj").strip()
    title = file_name.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] or f"Khoj source {index}"
    snippet = " ".join(compiled.split())
    if len(snippet) > 260:
        snippet = snippet[:257] + "..."
    return {
        "doc_type": "khoj",
        "doc_type_label": "Khoj",
        "title": title,
        "source_path": item.get("uri") or item.get("file") or "",
        "snippet": snippet,
        # Keep a longer version for answer synthesis. The UI still uses
        # `snippet`, while the LLM layer can use this richer context.
        "content": compiled[:4000] + ("..." if len(compiled) > 4000 else ""),
        "created_at": "",
    }


def _extract_sources(references: Any) -> list[dict[str, Any]]:
    if not references:
        return []

    context: Any = references
    if isinstance(references, dict):
        context = references.get("context") or references.get("references") or []

    sources: list[dict[str, Any]] = []
    if isinstance(context, list):
        for index, item in enumerate(context, 1):
            if isinstance(item, dict):
                sources.append(_format_source(item, index))
    return sources


def _extract_conversation_id(data: dict[str, Any]) -> str | None:
    refs = data.get("references")
    if isinstance(refs, dict):
        metadata = refs.get("metadata")
        if isinstance(metadata, dict):
            conversation_id = metadata.get("conversationId")
            if conversation_id:
                return str(conversation_id)
    metadata = data.get("metadata")
    if isinstance(metadata, dict) and metadata.get("conversationId"):
        return str(metadata["conversationId"])
    return None


def ask_khoj(settings: Settings, query: str) -> KhojAnswer:
    if not is_khoj_enabled(settings):
        raise KhojClientError("Khoj integration is disabled.")

    cfg = khoj_config(settings)
    base_url = _base_url(settings)
    endpoint = str(cfg.get("chat_endpoint", "/api/chat"))
    client = _client_name(settings)
    timeout = int(cfg.get("timeout_seconds", 90))
    mode = str(cfg.get("mode", "default"))
    conversation_id = str(cfg.get("conversation_id", "") or "").strip() or None

    payload: dict[str, Any] = {
        "q": _build_query(query, mode),
        "n": int(cfg.get("results", 7)),
        "stream": False,
        "create_new": bool(cfg.get("create_new", False)),
    }
    if conversation_id:
        payload["conversation_id"] = conversation_id

    url = f"{base_url}{endpoint}?{urllib.parse.urlencode({'client': client})}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_headers(settings),
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - user configured localhost endpoint.
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise KhojClientError(str(exc)) from exc

    answer = str(data.get("response") or data.get("answer") or "").strip()
    if not answer:
        raise KhojClientError(f"Khoj returned no answer: {data!r}"[:500])

    return KhojAnswer(
        answer=answer,
        sources=_extract_sources(data.get("references")),
        conversation_id=_extract_conversation_id(data),
        raw=data,
    )


def search_khoj(settings: Settings, query: str) -> list[dict[str, Any]]:
    """Retrieve relevant Khoj sources without asking Khoj to generate an answer."""
    if not is_khoj_enabled(settings):
        raise KhojClientError("Khoj integration is disabled.")

    cfg = khoj_config(settings)
    base_url = _base_url(settings)
    endpoint = str(cfg.get("search_endpoint", "/api/search"))
    timeout = int(cfg.get("search_timeout_seconds", cfg.get("timeout_seconds", 45)))
    client = _client_name(settings)
    params = {
        "client": client,
        "q": query,
        "n": int(cfg.get("results", 7)),
        "t": str(cfg.get("search_type", "all") or "all"),
        "r": "false",
        "dedupe": "true",
    }
    url = f"{base_url}{endpoint}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers=_headers(settings), method="GET")

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - user configured localhost endpoint.
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise KhojClientError(str(exc)) from exc

    if not isinstance(data, list):
        raise KhojClientError(f"Khoj search returned unexpected data: {data!r}"[:500])

    sources: list[dict[str, Any]] = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            continue
        additional = item.get("additional") if isinstance(item.get("additional"), dict) else {}
        merged = {
            **additional,
            "entry": item.get("entry", ""),
            "compiled": additional.get("compiled") or item.get("entry", ""),
            "score": item.get("score"),
            "corpus_id": item.get("corpus_id"),
        }
        source = _format_source(merged, index)
        source["score"] = item.get("score")
        source["corpus_id"] = item.get("corpus_id")
        sources.append(source)
    return sources


def sync_file_to_khoj(settings: Settings, path: str | Path, regenerate: bool = False) -> dict[str, Any]:
    """Index one local file into Khoj's long-term content index."""
    if not is_khoj_enabled(settings):
        return {"ok": False, "skipped": True, "message": "Khoj integration is disabled."}

    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        return {"ok": False, "message": f"File not found: {file_path}"}

    cfg = khoj_config(settings)
    base_url = _base_url(settings)
    client = _client_name(settings)
    timeout = int(cfg.get("index_timeout_seconds", cfg.get("timeout_seconds", 120)))
    endpoint = str(cfg.get("content_endpoint", "/api/content"))
    method = "PUT" if regenerate else "PATCH"
    boundary = "----PersonalButlerKhojBoundary"
    body = _multipart_file_body("files", file_path, boundary)
    query = urllib.parse.urlencode({"client": client})
    url = f"{base_url}{endpoint}?{query}"

    request = urllib.request.Request(
        url,
        data=body,
        headers=_headers(settings, f"multipart/form-data; boundary={boundary}"),
        method=method,
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - user configured localhost endpoint.
            text = response.read().decode("utf-8", errors="replace")
        return {"ok": True, "message": f"Khoj 已索引：{file_path.name}", "response": text}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"Khoj 索引失败：{exc}"}


def get_khoj_files(settings: Settings, truncated: bool = True) -> dict[str, Any]:
    if not is_khoj_enabled(settings):
        return {"ok": False, "skipped": True, "message": "Khoj integration is disabled."}

    cfg = khoj_config(settings)
    base_url = _base_url(settings)
    client = _client_name(settings)
    timeout = int(cfg.get("timeout_seconds", 90))
    query = urllib.parse.urlencode({"client": client, "truncated": str(truncated).lower()})
    url = f"{base_url}/api/content/files?{query}"
    request = urllib.request.Request(url, headers=_headers(settings), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            data = json.loads(response.read().decode("utf-8"))
        return {"ok": True, **data}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": str(exc)}
