# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ScriptDir

try {
    $ver = (Get-Content -Path (Join-Path $ScriptDir "AGENT_VERSION") -Raw).Trim()
    if (-not $ver) {
        throw "AGENT_VERSION est vide."
    }

    $distDir = Join-Path $ScriptDir "dist"
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null

    $outExe = Join-Path $distDir "EchoDesktopAgent-Setup.exe"
    $env:CGO_ENABLED = "0"
    $env:GOOS = "windows"
    $env:GOARCH = "amd64"

    $ldflags = "-s -w -H=windowsgui -X echo-desktop-agent/internal/config.AgentVersion=$ver"
    & go build -trimpath "-ldflags=$ldflags" -o $outExe ./cmd/echo-desktop-agent
    if ($LASTEXITCODE -ne 0) {
        throw "go build a échoué (code $LASTEXITCODE)."
    }

    $hash = (Get-FileHash -Path $outExe -Algorithm SHA256).Hash.ToLowerInvariant()
    $shaFile = Join-Path $distDir "EchoDesktopAgent-Setup.exe.sha256"
    [System.IO.File]::WriteAllText($shaFile, "$hash  EchoDesktopAgent-Setup.exe`n", (New-Object System.Text.UTF8Encoding($false)))

    $sizeBytes = (Get-Item $outExe).Length
    $manifest = [ordered]@{
        version    = $ver
        filename   = "EchoDesktopAgent-Setup.exe"
        sha256     = $hash
        size_bytes = $sizeBytes
        platform   = "windows-x64"
        built_at   = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
    } | ConvertTo-Json -Depth 4
    $manifestFile = Join-Path $distDir "manifest.json"
    [System.IO.File]::WriteAllText($manifestFile, ($manifest -replace "`r`n", "`n") + "`n", (New-Object System.Text.UTF8Encoding($false)))

    Write-Host "Built $outExe (v$ver, $sizeBytes bytes, sha256=$hash)"
}
finally {
    Remove-Item Env:CGO_ENABLED -ErrorAction SilentlyContinue
    Remove-Item Env:GOOS -ErrorAction SilentlyContinue
    Remove-Item Env:GOARCH -ErrorAction SilentlyContinue
    Pop-Location
}
