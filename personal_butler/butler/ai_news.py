from __future__ import annotations

import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .push import PushResult, send_all
from .storage import insert_news_digest


KEYWORDS = {
    "ai",
    "agent",
    "agents",
    "llm",
    "model",
    "openai",
    "gpt",
    "claude",
    "gemini",
    "deepmind",
    "anthropic",
    "reasoning",
    "benchmark",
    "multimodal",
    "open source",
    "safety",
    "人工智能",
    "大模型",
    "智能体",
}


@dataclass
class NewsItem:
    title: str
    link: str
    source: str
    published: datetime | None
    summary: str = ""

    @property
    def score(self) -> int:
        text = f"{self.title} {self.summary}".lower()
        return sum(2 if keyword in self.title.lower() else 1 for keyword in KEYWORDS if keyword in text)


def _clean_text(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _child_text(element: ET.Element, names: tuple[str, ...]) -> str:
    for child in list(element):
        local_name = child.tag.rsplit("}", 1)[-1].lower()
        if local_name in names:
            return child.text or ""
    return ""


def _item_link(element: ET.Element) -> str:
    for child in list(element):
        local_name = child.tag.rsplit("}", 1)[-1].lower()
        if local_name != "link":
            continue
        href = child.attrib.get("href")
        if href:
            return href
        if child.text:
            return child.text
    return ""


def fetch_rss(source: dict[str, Any], timeout: int = 20) -> list[NewsItem]:
    request = urllib.request.Request(
        source["url"],
        headers={"User-Agent": "PersonalButlerSystem/0.1 (+local automation)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - configured RSS source.
        data = response.read()

    root = ET.fromstring(data)
    candidates = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() in {"item", "entry"}]
    items: list[NewsItem] = []
    for node in candidates:
        title = _clean_text(_child_text(node, ("title",)))
        if not title:
            continue
        summary = _clean_text(_child_text(node, ("description", "summary", "content")))
        published = _parse_date(_child_text(node, ("pubdate", "published", "updated", "date")))
        items.append(
            NewsItem(
                title=title,
                link=_item_link(node),
                source=source.get("name", source["url"]),
                published=published,
                summary=summary[:240],
            )
        )
    return items


def collect_news(settings: Settings) -> tuple[list[NewsItem], list[str], bool]:
    cfg = settings.raw["news"]
    cutoff = datetime.now(timezone.utc) - timedelta(hours=int(cfg.get("lookback_hours", 36)))
    fallback_cutoff = datetime.now(timezone.utc) - timedelta(days=int(cfg.get("fallback_max_age_days", 7)))
    errors: list[str] = []
    fresh_items: list[NewsItem] = []
    fallback_items: list[NewsItem] = []
    seen: set[str] = set()

    for source in cfg.get("sources", []):
        try:
            for item in fetch_rss(source):
                key = item.link or item.title
                if key in seen:
                    continue
                seen.add(key)
                if not item.published or item.published >= cutoff:
                    fresh_items.append(item)
                elif bool(cfg.get("fallback_to_latest", True)) and item.published >= fallback_cutoff:
                    fallback_items.append(item)
        except Exception as exc:  # noqa: BLE001 - keep other sources working.
            errors.append(f"{source.get('name', source.get('url'))}: {exc}")

    used_fallback = not fresh_items and bool(cfg.get("fallback_to_latest", True))
    items = fresh_items if fresh_items else fallback_items
    items.sort(key=lambda item: (item.score, item.published or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return items[: int(cfg.get("max_items", 12))], errors, used_fallback


def build_digest(settings: Settings) -> tuple[str, str, list[dict[str, Any]], list[str]]:
    items, errors, used_fallback = collect_news(settings)
    today = datetime.now().strftime("%Y-%m-%d")
    title = f"每日 AI 资讯摘要 - {today}"

    lines = [f"# {title}", ""]
    if not items:
        lines.extend(
            [
                "今天没有成功抓取到新的 AI 资讯。",
                "",
                "你可以检查网络、RSS 源地址，或稍后重新运行。",
            ]
        )
    else:
        if used_fallback:
            lines.extend(
                [
                    "最近 36 小时内没有检测到新条目，以下自动回退展示最近 7 天内的 AI 资讯。",
                    "",
                ]
            )
        lines.extend(["## 今日重点", ""])
        for index, item in enumerate(items, 1):
            date_value = item.published.astimezone().strftime("%Y-%m-%d %H:%M") if item.published else "时间未知"
            link_text = f" ([原文]({item.link}))" if item.link else ""
            lines.append(f"{index}. **{item.title}** — {item.source}，{date_value}{link_text}")
            if item.summary:
                lines.append(f"   - {item.summary}")
        lines.extend(
            [
                "",
                "## 建议跟进",
                "",
                "- 把与个人知识库、自动化、Agent、模型能力升级相关的条目加入后续阅读。",
                "- 对需要实操验证的工具，单独记录到学习笔记目录再导入知识库。",
            ]
        )

    if errors:
        lines.extend(["", "## 抓取异常", ""])
        lines.extend([f"- {error}" for error in errors])

    sources = [{"title": item.title, "source": item.source, "link": item.link} for item in items]
    return title, "\n".join(lines).strip() + "\n", sources, errors


def save_digest(settings: Settings, title: str, content: str, sources: list[dict[str, Any]]) -> Path:
    settings.report_dir.mkdir(parents=True, exist_ok=True)
    filename = f"ai_news_{datetime.now().strftime('%Y%m%d')}.md"
    path = settings.report_dir / filename
    path.write_text(content, encoding="utf-8")
    insert_news_digest(
        settings.db_path,
        digest_date=datetime.now().strftime("%Y-%m-%d"),
        title=title,
        content=content,
        sources=sources,
    )
    return path


def run_daily_news(settings: Settings, send: bool = False) -> tuple[Path, list[PushResult]]:
    title, content, sources, _errors = build_digest(settings)
    path = save_digest(settings, title, content, sources)
    results: list[PushResult] = []
    if send:
        results = send_all(settings, title, content)
    return path, results
