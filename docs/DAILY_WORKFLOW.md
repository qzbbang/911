# 每日自动流程

无人值守任务会依次执行：

1. 同步 Prompt 模板
2. 导入 `data/inbox` 下的新资料
3. 抓取 AI 资讯 RSS
4. 生成 Markdown 摘要
5. 按配置推送到企业微信或 Server 酱

## 手动运行

```powershell
python -m personal_butler.butler.cli run-daily
```

带手机推送：

```powershell
python -m personal_butler.butler.cli run-daily --send
```

