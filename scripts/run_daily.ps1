param(
    [switch]$Send
)

$ErrorActionPreference = "Stop"
$Workspace = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Workspace

$LogDir = Join-Path $Workspace "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir ("daily-" + (Get-Date -Format "yyyyMMdd") + ".log")

$ArgsList = @("-m", "personal_butler.butler.cli", "run-daily")
if ($Send) {
    $ArgsList += "--send"
}

"[$(Get-Date -Format s)] Personal Butler daily task started" | Out-File -FilePath $LogFile -Append -Encoding utf8
python @ArgsList 2>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
"[$(Get-Date -Format s)] Personal Butler daily task finished" | Out-File -FilePath $LogFile -Append -Encoding utf8

