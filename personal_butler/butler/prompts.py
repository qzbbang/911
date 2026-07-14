from __future__ import annotations

import re
from pathlib import Path
from string import Formatter
from typing import Any

from .config import Settings
from .storage import get_prompt, list_prompts, upsert_prompt


DEFAULT_TEMPLATES: dict[str, str] = {
    "daily_review.md": """---
name: daily_review
title: 每日复盘
tags: daily, review
variables: date, notes, tomorrow
---
请帮我做 {date} 的每日复盘：

## 今日记录
{notes}

## 明日计划
{tomorrow}

请输出：
1. 今天完成了什么
2. 哪些事值得复盘
3. 明天最重要的 3 件事
4. 需要提醒我的风险
""",
    "finance_check.md": """---
name: finance_check
title: 财务记录分析
tags: finance, analysis
variables: period, records
---
请基于以下 {period} 财务记录做分析：

{records}

请输出：
1. 收支概览
2. 异常支出提醒
3. 可优化预算项
4. 下周期建议
""",
    "learning_note_summarizer.md": """---
name: learning_note_summarizer
title: 学习笔记摘要
tags: learning, summary
variables: topic, notes
---
请整理关于「{topic}」的学习笔记：

{notes}

请输出：
1. 核心知识点
2. 易混淆点
3. 可以立刻实践的步骤
4. 进一步学习问题清单
""",
    "schedule_planner.md": """---
name: schedule_planner
title: 日程规划助手
tags: schedule, planning
variables: date, schedule
---
请根据 {date} 的日程安排，帮我优化当天计划：

{schedule}

请输出：
1. 时间冲突检查
2. 优先级排序
3. 建议预留的缓冲时间
4. 当天提醒文案
""",
}


class SafeFormatDict(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _parse_scalar(value: str) -> list[str] | str:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if "," in value:
        return [part.strip().strip("'\"") for part in value.split(",") if part.strip()]
    return value.strip("'\"")


def parse_template(text: str, fallback_name: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            raw_meta, body = parts[1], parts[2].lstrip()
            for line in raw_meta.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                meta[key.strip()] = _parse_scalar(value)

    name = str(meta.get("name") or fallback_name)
    title = str(meta.get("title") or name)
    tags = meta.get("tags") or []
    variables = meta.get("variables") or sorted({field for _, field, _, _ in Formatter().parse(body) if field})
    if isinstance(tags, str):
        tags = [tags] if tags else []
    if isinstance(variables, str):
        variables = [variables] if variables else []

    return {
        "name": name,
        "title": title,
        "tags": tags,
        "variables": variables,
        "body": body.strip() + "\n",
    }


def ensure_default_templates(settings: Settings) -> None:
    settings.prompt_template_dir.mkdir(parents=True, exist_ok=True)
    for filename, content in DEFAULT_TEMPLATES.items():
        path = settings.prompt_template_dir / filename
        if not path.exists():
            path.write_text(content, encoding="utf-8")


def sync_templates(settings: Settings) -> int:
    ensure_default_templates(settings)
    count = 0
    for path in sorted(settings.prompt_template_dir.glob("*.md")):
        data = parse_template(path.read_text(encoding="utf-8"), path.stem)
        upsert_prompt(
            settings.db_path,
            name=data["name"],
            title=data["title"],
            tags=data["tags"],
            body=data["body"],
            variables=data["variables"],
        )
        count += 1
    return count


def render_prompt(settings: Settings, name: str, values: dict[str, str]) -> str:
    prompt = get_prompt(settings.db_path, name)
    if prompt is None:
        available = ", ".join([row["name"] for row in list_prompts(settings.db_path)]) or "暂无"
        raise KeyError(f"未找到 Prompt：{name}。可用模板：{available}")
    return re.sub(r"\n{3,}", "\n\n", prompt["body"].format_map(SafeFormatDict(values))).strip() + "\n"


def prompt_detail(settings: Settings, name: str) -> dict[str, Any]:
    prompt = get_prompt(settings.db_path, name)
    if prompt is None:
        raise KeyError(f"未找到 Prompt：{name}")
    return dict(prompt)

