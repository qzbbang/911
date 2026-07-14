# 无人值守与开机自动启动

本项目使用 Windows 计划任务实现无人值守。

## 安装

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_startup_task.ps1 -Time 08:30 -Send
```

会创建两个任务：

- `PersonalButlerDailyAI`：每天指定时间运行
- `PersonalButlerLogon`：用户登录时运行

如果当前 Windows 权限不允许创建“登录触发”的计划任务，安装脚本会自动改用当前用户“启动”文件夹兜底，创建：

```text
PersonalButlerLogon.cmd
```

这样电脑开机并登录后仍会自动执行一次。

如果暂时不想推送手机，去掉 `-Send`：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_startup_task.ps1 -Time 08:30
```

## 查看状态

```powershell
python -m personal_butler.butler.cli autostart status
```

## 删除

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall_startup_task.ps1
```

## 日志

每次自动运行的日志会写入：

```text
logs/daily-YYYYMMDD.log
```
