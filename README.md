# Personal Butler System

这是一个轻量本地个人管家骨架，当前覆盖以下能力：

1. 导入个人知识库资料：学习笔记、财务记录、日程记录
2. 自动生成“每日 AI 资讯摘要”
3. 手机推送：企业微信机器人 / Server 酱
4. Prompt 模板库管理
5. Windows 开机/每日自动运行，实现无人值守

## 快速开始

```powershell
python -m personal_butler.butler.cli init
```

初始化后会生成：

- `config/settings.json`：本地配置
- `data/personal_butler.sqlite3`：本地数据库
- `prompts/templates/*.md`：默认 Prompt 模板

## 放入资料

把资料放到：

- 学习笔记：`data/inbox/learning_notes`
- 财务记录：`data/inbox/finance_records`
- 日程记录：`data/inbox/schedule_records`

然后运行：

```powershell
python -m personal_butler.butler.cli import all
```

## 每日 AI 资讯摘要

```powershell
python -m personal_butler.butler.cli news
```

报告会保存到 `data/reports`。

## 手机推送

1. 复制 `.env.example` 为 `.env`，然后填入 Server 酱 SendKey。
2. 修改 `config/settings.json`：

```json
{
  "push": {
    "enabled": true,
    "channels": {
      "wecom": { "enabled": true },
      "server_chan": { "enabled": false }
    }
  }
}
```

测试：

```powershell
.\personal-butler.cmd push test
```

推荐的 `.env` 写法：

```text
SERVER_CHAN_SENDKEY=SCTxxxxxxxxxxxxxxxx
```

生成资讯并推送：

```powershell
.\personal-butler.cmd news --send
```

如果继续使用 `python -m personal_butler.butler.cli ...`，需要先进入项目根目录：

```powershell
Set-Location -LiteralPath "E:\workpace\Personal Butler System\02-代码文档"
python -m personal_butler.butler.cli push test
```

## Prompt 模板库

```powershell
python -m personal_butler.butler.cli prompt sync
python -m personal_butler.butler.cli prompt list
python -m personal_butler.butler.cli prompt render daily_review -v date=2026-07-10 -v notes=今天完成了系统搭建 -v tomorrow=继续接入自动化
```

## 无人值守

创建 Windows 计划任务：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_startup_task.ps1 -Time 08:30 -Send
```

如果系统拒绝创建登录触发任务，脚本会自动写入当前用户启动文件夹作为兜底。

查看任务状态：

```powershell
python -m personal_butler.butler.cli autostart status
```

删除任务：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall_startup_task.ps1
```

## 手机上传与交互

启动手机网页端：

```powershell
.\personal-butler.cmd serve
```

然后用手机打开终端里显示的地址，例如：

```text
http://192.168.1.23:8765/
```

第一次打开会要求输入访问口令，口令保存在 `.env` 里的 `MOBILE_ACCESS_TOKEN`。

手机和电脑在同一个 Wi‑Fi 下可直接访问。出门在外访问可用 Tailscale 或 Cloudflare Tunnel。详细说明见：

```text
docs/MOBILE_ACCESS.md
docs/REMOTE_ACCESS.md
```

## DeepSeek ?????

???????? DeepSeek???????

```text
docs/DEEPSEEK_SETUP.md
```
