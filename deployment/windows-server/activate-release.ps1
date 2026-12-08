[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ArchivePath,

    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[0-9a-fA-F]{7,40}$")]
    [string]$ReleaseId,

    [ValidateRange(1, 20)]
    [int]$RetainReleases = 3
    ,
    [string]$Root = "C:\Users\Administrator\Desktop\DailyNews"
)

$ErrorActionPreference = "Stop"

$root = [IO.Path]::GetFullPath($Root)
$incoming = Join-Path $root "incoming"
$releases = Join-Path $root "releases"
$activeFile = Join-Path $root "active-release.txt"
$releasePath = Join-Path $releases $ReleaseId
$archive = [IO.Path]::GetFullPath($ArchivePath)
$incomingPrefix = [IO.Path]::GetFullPath($incoming) + [IO.Path]::DirectorySeparatorChar
$releasesPrefix = [IO.Path]::GetFullPath($releases) + [IO.Path]::DirectorySeparatorChar
$entryHtmlName = [Text.Encoding]::UTF8.GetString(
    [Convert]::FromBase64String(
        "5YaF6KOF6KO95ZOB44OH44Kk44Oq44O844OL44Ol44O844K5Lmh0bWw="
    )
)

if (-not $archive.StartsWith($incomingPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Archive must be located under $incoming"
}
if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
    throw "Archive was not found: $archive"
}

New-Item -ItemType Directory -Path $releases -Force | Out-Null

if (-not (Test-Path -LiteralPath $releasePath)) {
    $staging = Join-Path $releases (".staging_" + $ReleaseId + "_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $staging | Out-Null
    if (-not ([IO.Path]::GetFullPath($staging)).StartsWith($releasesPrefix, [StringComparison]::OrdinalIgnoreCase) -or
        -not ([IO.Path]::GetFullPath($releasePath)).StartsWith($releasesPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Staging and release must remain inside the releases directory."
    }

    try {
        & tar.exe -xf $archive -C $staging
        if ($LASTEXITCODE -ne 0) {
            throw "tar.exe failed with exit code $LASTEXITCODE"
        }

        $sourceHtml = Join-Path $staging $entryHtmlName
        $required = @(
            $sourceHtml,
            (Join-Path $staging "source-list-preview.html"),
            (Join-Path $staging "currency-conversion-preview.html"),
            (Join-Path $staging "exchange_rates.js"),
            (Join-Path $staging "dailynews_annotations.js"),
            (Join-Path $staging "source_list_data.js"),
            (Join-Path $staging "news_data.js"),
            (Join-Path $staging "insights_data.js"),
            (Join-Path $staging "dailynews_client.js"),
            (Join-Path $staging "dailynews_header.js"),
            (Join-Path $staging "dailynews_header.css"),
            (Join-Path $staging "page_images\header_automotive_20261016.png"),
            (Join-Path $staging "page_images\header_automotive_20261016.webp"),
            (Join-Path $staging "dailynews_account.js"),
            (Join-Path $staging "dailynews_activity.js"),
            (Join-Path $staging "dailynews_sources.js"),
            (Join-Path $staging "release_history.js"),
            (Join-Path $staging "images"),
            (Join-Path $staging "page_images")
        )
        foreach ($item in $required) {
            if (-not (Test-Path -LiteralPath $item)) {
                throw "Required release item was not found: $item"
            }
        }

        $reportFile = Join-Path $staging 'idea-report-methods.json'
        if (Test-Path -LiteralPath $reportFile) {
            $reportDir = Join-Path $root 'data\idea-report-methods'
            New-Item -ItemType Directory -Path $reportDir -Force | Out-Null
            Move-Item -LiteralPath $reportFile -Destination (Join-Path $reportDir "$ReleaseId.json") -Force
        }
        Copy-Item -LiteralPath $sourceHtml -Destination (Join-Path $staging "index.html")
        [IO.File]::WriteAllText(
            (Join-Path $staging "release.json"),
            (@{
                    releaseId  = $ReleaseId
                    activatedAt = (Get-Date).ToUniversalTime().ToString("o")
                } | ConvertTo-Json),
            (New-Object Text.UTF8Encoding($false))
        )
        Move-Item -LiteralPath $staging -Destination $releasePath
    }
    catch {
        if (Test-Path -LiteralPath $staging) {
            Remove-Item -LiteralPath $staging -Recurse -Force
        }
        throw
    }
}

$temporaryActiveFile = "$activeFile.tmp"
[IO.File]::WriteAllText(
    $temporaryActiveFile,
    $ReleaseId + [Environment]::NewLine,
    (New-Object Text.UTF8Encoding($false))
)
Move-Item -LiteralPath $temporaryActiveFile -Destination $activeFile -Force
Remove-Item -LiteralPath $archive -Force

# Every release contains the complete image set, so retain only rollback-ready generations.
$releaseDirectories = @(
    Get-ChildItem -LiteralPath $releases -Directory -Force |
        Where-Object { $_.Name -match "^[0-9a-fA-F]{40}$" } |
        Sort-Object LastWriteTimeUtc -Descending
)
$retained = New-Object "System.Collections.Generic.HashSet[string]" (
    [StringComparer]::OrdinalIgnoreCase
)
[void]$retained.Add($ReleaseId)
foreach ($directory in $releaseDirectories) {
    if ($retained.Count -ge $RetainReleases) {
        break
    }
    [void]$retained.Add($directory.Name)
}

foreach ($directory in $releaseDirectories) {
    if ($retained.Contains($directory.Name)) {
        continue
    }

    $candidate = [IO.Path]::GetFullPath($directory.FullName)
    if (-not $candidate.StartsWith(
            $releasesPrefix,
            [StringComparison]::OrdinalIgnoreCase
        )) {
        throw "Refusing to remove a release outside $releases"
    }

    try {
        Remove-Item -LiteralPath $candidate -Recurse -Force
        Write-Host "Removed expired DailyNews release: $($directory.Name)"
    }
    catch {
        Write-Warning "Could not remove expired release $($directory.Name): $_"
    }
}

Write-Host "Activated DailyNews release: $ReleaseId"
