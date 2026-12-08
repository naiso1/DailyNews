[CmdletBinding()]
param(
    [ValidateSet("interior", "exterior")][string]$Edition = "interior",
    [string]$Server = "Administrator@IEWEB01",
    [string]$IdentityFile = "$env:USERPROFILE\.ssh\dailynews_ieweb01"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'remote-command.ps1')
if ($Edition -eq "exterior") {
    & (Join-Path $PSScriptRoot "deploy-exterior.ps1") -Server $Server -IdentityFile $IdentityFile
    if (-not $?) { throw "Exterior deployment failed." }
    return
}

$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$releaseId = (& git -C $repo rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $releaseId -notmatch "^[0-9a-f]{40}$") {
    throw "Could not determine the Git commit ID."
}

$entryHtmlName = [Text.Encoding]::UTF8.GetString(
    [Convert]::FromBase64String(
        "5YaF6KOF6KO95ZOB44OH44Kk44Oq44O844OL44Ol44O844K5Lmh0bWw="
    )
)
$required = @(
    $entryHtmlName,
    "header-layout-test.html",
    "activity-preview.html",
    "source-list-preview.html",
    "currency-conversion-preview.html",
    "exchange_rates.js",
    "dailynews_annotations.js",
    "dailynews_exterior_tags.js",
    "dailynews_event_tags.js",
    "source_list_data.js",
    "news_data.js",
    "policy_data.js",
    "dailynews_policy.js",
    "policy_highlights.js",
    "insights_data.js",
    "dailynews_client.js",
    "dailynews_copilot.js",
    "dailynews_copilot.css",
    "dailynews_copilot_companion.js",
    "dailynews_copilot_companion.css",
    "dailynews_header.js",
    "dailynews_header.css",
    "dailynews_config.js",
    "dailynews_account.js",
    "dailynews_reports.js",
    "dailynews_activity.js",
    "dailynews_sources.js",
    "release_history.js",
    "setup",
    "images",
    "page_images"
)
foreach ($item in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $repo $item))) {
        throw "Required public item was not found: $item"
    }
}

$publicChanges = @(& git -C $repo status --porcelain -- @required)
if ($LASTEXITCODE -ne 0) {
    throw "Could not inspect the public file status."
}
if ($publicChanges.Count -gt 0) {
    throw "Public files must be committed before deployment:`n$($publicChanges -join [Environment]::NewLine)"
}

$healthUrl = "http://IEWEB01:8082/health"
try {
    $currentHealth = Invoke-RestMethod $healthUrl -TimeoutSec 5
    if ($currentHealth.status -eq "ok" -and $currentHealth.release -eq $releaseId) {
        Write-Host "DailyNews is already current: $releaseId" -ForegroundColor Green
        return
    }
}
catch {
    Write-Host "DailyNews health check is unavailable; continuing deployment."
}

$temporaryDirectory = Join-Path $env:TEMP "DailyNewsDeploy"
New-Item -ItemType Directory -Path $temporaryDirectory -Force | Out-Null
$archive = Join-Path $temporaryDirectory "$releaseId.tar"
if (Test-Path -LiteralPath $archive) {
    Remove-Item -LiteralPath $archive -Force
}

Push-Location $repo
try {
    & tar.exe -cf $archive -- @required
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create the release archive."
    }
    # Only department-visible citation labels travel to IEWEB01. Never package
    # the workstation catalog, private browser profile or retrieval receipts.
    $catalog = Join-Path $env:LOCALAPPDATA 'DailyNewsRuntime\report-ideas\catalog.json'
    if (Test-Path -LiteralPath $catalog) {
        $methodMap = @{}
        $entries = @((Get-Content -Raw -Encoding UTF8 -LiteralPath $catalog | ConvertFrom-Json))
        $newPages = Join-Path (Split-Path $catalog) 'new-pages.json'
        if (Test-Path -LiteralPath $newPages) {
            $entries += @((Get-Content -Raw -Encoding UTF8 -LiteralPath $newPages | ConvertFrom-Json))
        }
        foreach ($entry in $entries) {
            if ($entry.verified -ne $true -or $entry.key -cnotmatch '^[0-9a-f]{32}$' -or [int]$entry.page -lt 1) { continue }
            $methodMap[$entry.key] = @{document=[string]$entry.document; page=[int]$entry.page; finding=[string]$entry.finding}
        }
        $manifestName = 'idea-report-methods.json'
        [IO.File]::WriteAllText((Join-Path $temporaryDirectory $manifestName), (ConvertTo-Json $methodMap -Depth 4), (New-Object Text.UTF8Encoding($false)))
        & tar.exe -rf $archive -C $temporaryDirectory $manifestName
        if ($LASTEXITCODE -ne 0) { throw "Could not package report references." }
    }
}
finally {
    Pop-Location
}

$sshOptions = @("-i", $IdentityFile, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2")
$remoteArchive = "Desktop/DailyNews/incoming/$releaseId.tar"
$remoteApp = "Desktop/DailyNews/app"

$prepareCommand = @"
New-Item -ItemType Directory -Path 'C:\Users\Administrator\Desktop\DailyNews\incoming' -Force | Out-Null
New-Item -ItemType Directory -Path 'C:\Users\Administrator\Desktop\DailyNews\app' -Force | Out-Null
"@
$prepareEncoded = New-DailyNewsRemoteCommand -Script $prepareCommand
& ssh -n @sshOptions $Server `
    "powershell.exe -NoProfile -NonInteractive -EncodedCommand $prepareEncoded"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to prepare the server incoming directory."
}

$appFiles = @(
    "server.js",
    "copilot-client.js",
    "copilot-comment-answers.js",
    "copilot-context.js",
    "report-prompt.js",
    "shared-identity.js",
    "migrate-shared-identity.js",
    "enable-shared-identity.ps1",
    "backup.js",
    "manage-mailing-list.js",
    "roster-mailing-list.js",
    "import_legacy.js",
    "activate-release.ps1",
    "restart-server.ps1",
    "install.ps1",
    "configure-iis.ps1"
)
foreach ($appFile in $appFiles) {
    $localAppFile = Join-Path $PSScriptRoot $appFile
    & scp @sshOptions $localAppFile "${Server}:${remoteApp}/$appFile"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to upload server application file: $appFile"
    }
}

& scp @sshOptions $archive "${Server}:$remoteArchive"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to upload the release archive."
}

$activate = "C:\Users\Administrator\Desktop\DailyNews\app\activate-release.ps1"
$remoteArchivePath = "C:\Users\Administrator\Desktop\DailyNews\incoming\$releaseId.tar"
$activateCommand = "& '$activate' -ArchivePath '$remoteArchivePath' -ReleaseId '$releaseId'"
$activateEncoded = New-DailyNewsRemoteCommand -Script $activateCommand
& ssh -n @sshOptions $Server `
    "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $activateEncoded"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to activate the release."
}

$restartCommand = "& 'C:\Users\Administrator\Desktop\DailyNews\app\restart-server.ps1' -Edition interior"
$restartEncoded = New-DailyNewsRemoteCommand -Script $restartCommand
& ssh -n @sshOptions $Server `
    "powershell.exe -NoProfile -NonInteractive -EncodedCommand $restartEncoded"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to restart the DailyNews server."
}

$health = $null
$deadline = (Get-Date).AddSeconds(30)
do {
    try {
        $health = Invoke-RestMethod $healthUrl -TimeoutSec 5
    }
    catch {
        Start-Sleep -Seconds 1
    }
} until (($health -and $health.release -eq $releaseId) -or (Get-Date) -ge $deadline)

if ($health.status -ne "ok" -or $health.release -ne $releaseId) {
    throw "DailyNews health check did not return the expected release."
}

Remove-Item -LiteralPath $archive -Force
Write-Host "DailyNews deployed: $releaseId" -ForegroundColor Green
Write-Host "URL: http://IEWEB01:8082/"
