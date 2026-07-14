param(
    [int]$Port = 8765,
    [string]$HostAddress = "0.0.0.0"
)

$ErrorActionPreference = "Stop"
$Workspace = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Workspace

python -m personal_butler.butler.cli serve --host $HostAddress --port $Port

