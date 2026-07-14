from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .ai_news import run_daily_news
from .config import WORKSPACE_ROOT, ensure_runtime_dirs, load_settings, write_example_config
from .knowledge import import_kind
from .mobile_server import serve_mobile
from .prompts import prompt_detail, render_prompt, sync_templates
from .push import send_all
from .storage import init_db, list_prompts


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_init(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    ensure_runtime_dirs(settings)
    write_example_config()
    settings_path = WORKSPACE_ROOT / "config" / "settings.json"
    if not settings_path.exists():
        shutil.copyfile(WORKSPACE_ROOT / "config" / "settings.example.json", settings_path)
    init_db(settings.db_path)
    prompt_count = sync_templates(settings)
    _print_json(
        {
            "ok": True,
            "message": "初始化完成",
            "settings": str(settings_path),
            "database": str(settings.db_path),
            "prompts_synced": prompt_count,
        }
    )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    ensure_runtime_dirs(settings)
    init_db(settings.db_path)
    stats = import_kind(settings, args.kind, Path(args.path) if args.path else None)
    _print_json(stats.__dict__)
    return 1 if stats.errors else 0


def cmd_news(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    ensure_runtime_dirs(settings)
    init_db(settings.db_path)
    path, results = run_daily_news(settings, send=args.send)
    _print_json(
        {
            "ok": True,
            "report": str(path),
            "push": [result.__dict__ for result in results],
        }
    )
    return 0


def cmd_push_test(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    results = send_all(settings, "个人管家测试推送", "如果你收到这条消息，说明手机推送已接通。")
    _print_json([result.__dict__ for result in results])
    return 0 if all(result.ok for result in results) else 1


def cmd_prompt_sync(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    ensure_runtime_dirs(settings)
    init_db(settings.db_path)
    count = sync_templates(settings)
    _print_json({"ok": True, "prompts_synced": count})
    return 0


def cmd_prompt_list(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    init_db(settings.db_path)
    _print_json([dict(row) for row in list_prompts(settings.db_path)])
    return 0


def cmd_prompt_show(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    init_db(settings.db_path)
    _print_json(prompt_detail(settings, args.name))
    return 0


def cmd_prompt_render(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    init_db(settings.db_path)
    values: dict[str, str] = {}
    for pair in args.value or []:
        if "=" not in pair:
            print(f"变量格式错误：{pair}，请使用 key=value", file=sys.stderr)
            return 2
        key, value = pair.split("=", 1)
        values[key] = value
    print(render_prompt(settings, args.name, values))
    return 0


def cmd_run_daily(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    ensure_runtime_dirs(settings)
    init_db(settings.db_path)
    prompt_count = sync_templates(settings)
    import_stats = import_kind(settings, "all")
    report_path, push_results = run_daily_news(settings, send=args.send)
    _print_json(
        {
            "ok": True,
            "prompts_synced": prompt_count,
            "import": import_stats.__dict__,
            "news_report": str(report_path),
            "push": [result.__dict__ for result in push_results],
        }
    )
    return 1 if import_stats.errors else 0


def cmd_autostart_status(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    names = [
        settings.raw["automation"]["task_name_daily"],
        settings.raw["automation"]["task_name_logon"],
    ]
    output: dict[str, object] = {}
    for name in names:
        ps_command = (
            f"$task = Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue; "
            "$task | Select-Object TaskName,TaskPath,State | ConvertTo-Json -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            detail = result.stdout.strip() or result.stderr.strip()
            output[name] = {"exists": bool(result.stdout.strip()), "detail": detail}
        except FileNotFoundError:
            output[name] = {"exists": False, "detail": "当前系统没有 powershell 命令"}
    appdata = os.environ.get("APPDATA")
    if appdata:
        startup_cmd = (
            Path(appdata)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
            / "PersonalButlerLogon.cmd"
        )
        output["StartupFolderFallback"] = {
            "exists": startup_cmd.exists(),
            "path": str(startup_cmd),
        }
    _print_json(output)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    serve_mobile(settings, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="personal-butler", description="个人管家本地自动化工具")
    parser.add_argument("--config", help="配置文件路径，默认 config/settings.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化配置、数据库和默认 Prompt")
    p_init.set_defaults(func=cmd_init)

    p_import = sub.add_parser("import", help="导入个人知识库资料")
    p_import.add_argument("kind", choices=["all", "learning_notes", "finance_records", "schedule_records"])
    p_import.add_argument("--path", help="指定导入路径；不填则使用配置里的默认目录")
    p_import.set_defaults(func=cmd_import)

    p_news = sub.add_parser("news", help="生成每日 AI 资讯摘要")
    p_news.add_argument("--send", action="store_true", help="生成后推送到手机")
    p_news.set_defaults(func=cmd_news)

    p_run = sub.add_parser("run-daily", help="无人值守日常任务：导入资料、同步 Prompt、生成资讯摘要")
    p_run.add_argument("--send", action="store_true", help="运行后推送到手机")
    p_run.set_defaults(func=cmd_run_daily)

    p_push = sub.add_parser("push", help="手机推送")
    push_sub = p_push.add_subparsers(dest="push_command", required=True)
    p_push_test = push_sub.add_parser("test", help="发送测试推送")
    p_push_test.set_defaults(func=cmd_push_test)

    p_prompt = sub.add_parser("prompt", help="Prompt 模板库")
    prompt_sub = p_prompt.add_subparsers(dest="prompt_command", required=True)
    p_prompt_sync = prompt_sub.add_parser("sync", help="同步 prompts/templates 到数据库")
    p_prompt_sync.set_defaults(func=cmd_prompt_sync)
    p_prompt_list = prompt_sub.add_parser("list", help="列出 Prompt 模板")
    p_prompt_list.set_defaults(func=cmd_prompt_list)
    p_prompt_show = prompt_sub.add_parser("show", help="查看 Prompt 模板")
    p_prompt_show.add_argument("name")
    p_prompt_show.set_defaults(func=cmd_prompt_show)
    p_prompt_render = prompt_sub.add_parser("render", help="渲染 Prompt 模板")
    p_prompt_render.add_argument("name")
    p_prompt_render.add_argument("-v", "--value", action="append", help="变量，格式 key=value")
    p_prompt_render.set_defaults(func=cmd_prompt_render)

    p_autostart = sub.add_parser("autostart", help="查看无人值守任务状态")
    autostart_sub = p_autostart.add_subparsers(dest="autostart_command", required=True)
    p_autostart_status = autostart_sub.add_parser("status", help="查看 Windows 计划任务状态")
    p_autostart_status.set_defaults(func=cmd_autostart_status)

    p_serve = sub.add_parser("serve", help="启动手机网页端：上传文件、查询知识库")
    p_serve.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    p_serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
