param(
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"

$Cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
if (-not $Cloudflared) {
    Write-Host "cloudflared is not installed."
    Write-Host "Install it first from: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
    Write-Host "After installation, run this script again."
    exit 1
}

Write-Host "Starting Cloudflare quick tunnel for http://localhost:$Port"
Write-Host "Keep this window open. Copy the https://*.trycloudflare.com URL to your phone."
cloudflared tunnel --url "http://localhost:$Port"

