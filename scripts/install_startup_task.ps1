param(
    [string]$Time = "08:30",
    [switch]$Send
)

$ErrorActionPreference = "Stop"
$Workspace = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$RunScript = Join-Path $Workspace "scripts\run_daily.ps1"

if (-not (Test-Path $RunScript)) {
    throw "Run script not found: $RunScript"
}

$SendArg = ""
if ($Send) {
    $SendArg = " -Send"
}

$DailyTaskName = "PersonalButlerDailyAI"
$LogonTaskName = "PersonalButlerLogon"
$Fso = New-Object -ComObject Scripting.FileSystemObject
$ShortRunScript = $Fso.GetFile($RunScript).ShortPath
$TaskCommand = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ShortRunScript$SendArg"

$PreviousErrorActionPreference = $ErrorActionPreference
$ErrorActionPreference = "Continue"

$DailyOutput = & schtasks.exe /Create /TN $DailyTaskName /SC DAILY /ST $Time /TR $TaskCommand /F 2>&1
$DailyExitCode = $LASTEXITCODE
$DailyOutput | Out-Host
if ($DailyExitCode -ne 0) {
    $ErrorActionPreference = $PreviousErrorActionPreference
    throw "Failed to create daily scheduled task."
}

$LogonOutput = & schtasks.exe /Create /TN $LogonTaskName /SC ONLOGON /TR $TaskCommand /F 2>&1
$LogonExitCode = $LASTEXITCODE
$ErrorActionPreference = $PreviousErrorActionPreference
if ($LogonExitCode -eq 0) {
    $LogonOutput | Out-Host
} else {
    Write-Host "Logon scheduled task was denied; using Startup folder fallback."
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $StartupCmd = Join-Path $StartupDir "PersonalButlerLogon.cmd"
    $StartupCommand = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$RunScript`"$SendArg"
    $CmdContent = "@echo off`r`n$StartupCommand`r`n"
    Set-Content -LiteralPath $StartupCmd -Value $CmdContent -Encoding Default
    Write-Host "Created Startup folder fallback: $StartupCmd"
}

Write-Host "Created unattended tasks:"
Write-Host "- ${DailyTaskName}: runs daily at $Time"
Write-Host "- ${LogonTaskName}: runs when the user logs on, or Startup folder fallback is used"
Write-Host "Log directory: $(Join-Path $Workspace 'logs')"
