# 出门在外访问个人管家

你的手机 Web App 默认运行在电脑上：

```powershell
.\personal-butler.cmd serve
```

如果你出门在外，不在同一个 Wi‑Fi 下，需要一个远程访问通道。

## 推荐方案 A：Tailscale 私有网络

适合长期使用，比较安全。

1. 电脑安装 Tailscale。
2. 手机安装 Tailscale。
3. 两边登录同一个账号。
4. 电脑运行：

```powershell
Set-Location -LiteralPath "E:\workpace\Personal Butler System\02-代码文档"
.\personal-butler.cmd serve
```

5. 手机用 Tailscale 分配给电脑的 IP 打开：

```text
http://电脑的TailscaleIP:8765/
```

## 方案 B：Cloudflare Tunnel 临时公网链接

适合临时测试，不需要路由器端口转发。

先启动个人管家：

```powershell
Set-Location -LiteralPath "E:\workpace\Personal Butler System\02-代码文档"
.\personal-butler.cmd serve
```

再打开另一个 PowerShell：

```powershell
Set-Location -LiteralPath "E:\workpace\Personal Butler System\02-代码文档"
powershell -ExecutionPolicy Bypass -File scripts\start_cloudflare_tunnel.ps1
```

终端会显示一个类似这样的地址：

```text
https://xxxx.trycloudflare.com
```

手机打开这个地址即可。

## 登录口令

手机 Web App 会要求输入访问口令。

口令保存在：

```text
E:\workpace\Personal Butler System\02-代码文档\.env
```

变量名：

```text
MOBILE_ACCESS_TOKEN=...
```

不要把这个口令发给别人。

## 做成手机桌面 App

手机浏览器打开个人管家后：

- iPhone Safari：分享按钮 → 添加到主屏幕
- Android Chrome：右上角菜单 → 添加到主屏幕

这样就会像 App 一样出现在手机桌面。

## 注意

- 电脑必须开机并运行 `.\personal-butler.cmd serve`
- 如果电脑休眠，手机就访问不了
- 如果使用 Cloudflare Tunnel，开 Tunnel 的窗口也不能关闭

