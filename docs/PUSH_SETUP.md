# 手机推送配置

## 企业微信机器人

1. 在企业微信群里添加“群机器人”。
2. 复制机器人 Webhook。
3. 设置环境变量：

```powershell
$env:WECOM_BOT_WEBHOOK="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的key"
```

4. 在 `config/settings.json` 打开：

```json
{
  "push": {
    "enabled": true,
    "channels": {
      "wecom": {
        "enabled": true
      }
    }
  }
}
```

## Server 酱

1. 获取 SendKey。
2. 推荐写入项目根目录的 `.env` 文件：

```text
SERVER_CHAN_SENDKEY=SCT你的SendKey
```

3. 在 `config/settings.json` 打开：

```json
{
  "push": {
    "enabled": true,
    "channels": {
      "server_chan": {
        "enabled": true
      }
    }
  }
}
```

## 测试

```powershell
python -m personal_butler.butler.cli push test
```
