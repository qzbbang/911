$ErrorActionPreference = "Continue"

schtasks /Delete /TN "PersonalButlerDailyAI" /F | Out-Host
schtasks /Delete /TN "PersonalButlerLogon" /F | Out-Host
$StartupCmd = Join-Path ([Environment]::GetFolderPath("Startup")) "PersonalButlerLogon.cmd"
if (Test-Path $StartupCmd) {
    Remove-Item -LiteralPath $StartupCmd -Force
    Write-Host "Deleted Startup folder fallback: $StartupCmd"
}

Write-Host "Deleted Personal Butler scheduled tasks."
