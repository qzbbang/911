$ErrorActionPreference = "Stop"
$Workspace = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Workspace

python -m personal_butler.butler.cli init
python -m personal_butler.butler.cli prompt list

