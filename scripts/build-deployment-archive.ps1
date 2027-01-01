param(
    [string]$Destination = (Join-Path (Split-Path -Parent $PSScriptRoot) "dist\yue-source.zip")
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not [System.IO.Path]::IsPathRooted($Destination)) {
    $Destination = Join-Path $ProjectRoot $Destination
}
$Destination = [System.IO.Path]::GetFullPath($Destination)
$OutputDirectory = Split-Path -Parent $Destination
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

if (Test-Path -LiteralPath $Destination) {
    throw "Refusing to overwrite an existing deployment archive: $Destination"
}

# Explicit whitelist: never include .env, .venv, .git, databases, backups,
# Telegram session files, Credential Manager exports, or migration bundles.
$RelativeItems = @(
    "app",
    "tests",
    "deploy",
    "scripts",
    "pyproject.toml",
    "uv.lock",
    "personality.md",
    ".env.example",
    "README.md",
    "CHANGELOG.md",
    "IMPLEMENTATION_STATUS.md",
    "PROVIDER_GUIDE.md",
    "GEMINI_CONVERSATION_INTEGRATION.md",
    "GEMINI_ERROR_HANDLING.md",
    "MEMORY_LIFECYCLE.md",
    "MTProto_Migration.md",
    "SECURITY.md",
    "DEPLOYMENT_AZURE_STUDENT.md"
)
$ExcludedDirectories = @(
    ".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "data", "dist", "backups", "secrets"
)
$ExcludedExtensions = @(
    ".pyc", ".pyo", ".sqlite", ".sqlite3", ".db", ".session", ".yuebundle",
    ".enc", ".cred", ".key", ".log", ".pem", ".p12", ".pfx", ".ppk", ".asc", ".gpg", ".age"
)
$StageDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ("yue-deploy-stage-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $StageDirectory | Out-Null

try {
    foreach ($RelativeItem in $RelativeItems) {
        $SourcePath = Join-Path $ProjectRoot $RelativeItem
        if (-not (Test-Path -LiteralPath $SourcePath)) {
            throw "Required deployment source item is missing: $RelativeItem"
        }

        if (Test-Path -LiteralPath $SourcePath -PathType Container) {
            $SourceRoot = (Resolve-Path -LiteralPath $SourcePath).Path
            Get-ChildItem -LiteralPath $SourceRoot -File -Recurse -Force | ForEach-Object {
                $RelativePath = $_.FullName.Substring($SourceRoot.Length).TrimStart([char[]]@('\', '/'))
                $Segments = $RelativePath -split '[\\/]'
                $ExcludedDirectory = $Segments | Where-Object { $ExcludedDirectories -contains $_ }
                $Extension = $_.Extension.ToLowerInvariant()
                $ForbiddenName = $_.Name -in @(".env", "credentials.json", "secrets.json", "id_rsa", "id_ed25519") -or
                    ($_.Name -like ".env.*" -and $_.Name -ne ".env.example")
                $ForbiddenStateFile = $_.Name -match '\.(sqlite3?|db)(-shm|-wal|-journal)?$' -or
                    $_.Name -match '\.session(-.*)?$'
                if (
                    $ExcludedDirectory -or
                    $ExcludedExtensions -contains $Extension -or
                    $ForbiddenName -or
                    $ForbiddenStateFile
                ) {
                    return
                }
                $TargetPath = Join-Path (Join-Path $StageDirectory $RelativeItem) $RelativePath
                $TargetParent = Split-Path -Parent $TargetPath
                New-Item -ItemType Directory -Force -Path $TargetParent | Out-Null
                Copy-Item -LiteralPath $_.FullName -Destination $TargetPath
            }
        }
        else {
            $TargetPath = Join-Path $StageDirectory $RelativeItem
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $TargetPath) | Out-Null
            Copy-Item -LiteralPath $SourcePath -Destination $TargetPath
        }
    }

    Compress-Archive -Path (Join-Path $StageDirectory "*") -DestinationPath $Destination -CompressionLevel Optimal
}
finally {
    Remove-Item -LiteralPath $StageDirectory -Recurse -Force -ErrorAction SilentlyContinue
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$Archive = [System.IO.Compression.ZipFile]::OpenRead($Destination)
try {
    $Forbidden = $Archive.Entries | Where-Object {
        $Name = $_.FullName.Replace('\', '/')
        $Name -match '(^|/)\.env$' -or
        $Name -match '(^|/)\.venv(/|$)' -or
        $Name -match '(^|/)\.git(/|$)' -or
        $Name -match '(^|/)(__pycache__|\.pytest_cache|\.ruff_cache|\.mypy_cache)(/|$)' -or
        $Name -match '\.(sqlite3?|db)(-shm|-wal|-journal)?$' -or
        $Name -match '\.session(-.*)?$' -or
        $Name -match '\.(yuebundle|enc|cred|key|pyc|pyo|log)$' -or
        $Name -match '(^|/)secrets?\.json$' -or
        $Name -match '\.(pem|p12|pfx|ppk|asc|gpg|age)$' -or
        $Name -match '(^|/)(id_rsa|id_ed25519)$'
    }
    if ($Forbidden) {
        throw "Deployment archive contains a prohibited file: $($Forbidden[0].FullName)"
    }
    $RequiredEntries = @("app/cli.py", "app/security/vault.py", "deploy/systemd/yue-telegram.service", "uv.lock")
    foreach ($RequiredEntry in $RequiredEntries) {
        if (-not ($Archive.Entries | Where-Object { $_.FullName -eq $RequiredEntry })) {
            throw "Deployment archive is missing required entry: $RequiredEntry"
        }
    }
}
finally {
    $Archive.Dispose()
}

$Info = Get-Item -LiteralPath $Destination
Write-Host "Deployment source archive created: $($Info.FullName)"
Write-Host "Archive size: $([Math]::Round($Info.Length / 1MB, 2)) MiB"
Write-Host "Whitelist verified; no .env, database, session, key or migration bundle included."
