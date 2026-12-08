# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ScriptDir

$ffmpegZipUrl = "https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip"
$ffmpegZipSha256 = "04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4"

try {
    $ver = (Get-Content -Path (Join-Path $ScriptDir "AGENT_VERSION") -Raw).Trim()
    if (-not $ver) {
        throw "AGENT_VERSION est vide."
    }

    $distDir = Join-Path $ScriptDir "dist"
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null

    # Préparation du binaire ffmpeg.exe.gz embarqué (-tags embed_ffmpeg)
    $ffmpegDir = Join-Path $ScriptDir "internal\ffmpegbin"
    $ffmpegGzPath = Join-Path $ffmpegDir "ffmpeg.exe.gz"
    $ffmpegGzTmpPath = Join-Path $ffmpegDir "ffmpeg.exe.gz.tmp"
    $ffmpegStampPath = Join-Path $ffmpegDir ".ffmpeg.stamp"

    $needFFmpegPrep = $true
    if ((Test-Path $ffmpegGzPath) -and ((Get-Item $ffmpegGzPath).Length -gt 0) -and (Test-Path $ffmpegStampPath)) {
        $existingStamp = (Get-Content -Path $ffmpegStampPath -Raw).Trim()
        if ($existingStamp -eq $ffmpegZipSha256) {
            $needFFmpegPrep = $false
        }
    }

    if ($needFFmpegPrep) {
        $cacheDir = Join-Path $distDir ".cache"
        New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
        $zipPath = Join-Path $cacheDir "ffmpeg-7.1.1-essentials_build.zip"

        $needDownload = $true
        if (Test-Path $zipPath) {
            $cachedHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($cachedHash -eq $ffmpegZipSha256) {
                $needDownload = $false
            } else {
                Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
            }
        }

        if ($needDownload) {
            Write-Host "Downloading FFmpeg 7.1.1 essentials..."
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $zipTmp = "$zipPath.tmp"
            Remove-Item -Force $zipTmp -ErrorAction SilentlyContinue
            Invoke-WebRequest -UseBasicParsing -Uri $ffmpegZipUrl -OutFile $zipTmp
            Move-Item -Force -Path $zipTmp -Destination $zipPath
        }

        $actualZipHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualZipHash -ne $ffmpegZipSha256) {
            Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
            throw "SHA-256 mismatch pour ${zipPath}: attendu $ffmpegZipSha256, obtenu $actualZipHash"
        }

        Add-Type -AssemblyName System.IO.Compression
        Add-Type -AssemblyName System.IO.Compression.FileSystem

        Remove-Item -Force $ffmpegGzTmpPath -ErrorAction SilentlyContinue
        $zip = $null
        $entryStream = $null
        $outStream = $null
        $gzStream = $null
        try {
            $zip = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
            $matches = @($zip.Entries | Where-Object {
                $_.FullName.Replace('\', '/').EndsWith('/bin/ffmpeg.exe', [System.StringComparison]::OrdinalIgnoreCase)
            })
            if ($matches.Count -ne 1) {
                throw "Entrée unique */bin/ffmpeg.exe introuvable dans $zipPath (trouvé $($matches.Count))"
            }

            $entryStream = $matches[0].Open()
            $outStream = [System.IO.File]::Create($ffmpegGzTmpPath)
            $gzStream = New-Object System.IO.Compression.GZipStream($outStream, [System.IO.Compression.CompressionLevel]::Optimal)
            $entryStream.CopyTo($gzStream)
        }
        finally {
            if ($gzStream -ne $null) { $gzStream.Dispose() }
            if ($outStream -ne $null) { $outStream.Dispose() }
            if ($entryStream -ne $null) { $entryStream.Dispose() }
            if ($zip -ne $null) { $zip.Dispose() }
        }

        if (-not (Test-Path $ffmpegGzTmpPath) -or ((Get-Item $ffmpegGzTmpPath).Length -le 0)) {
            Remove-Item -Force $ffmpegGzTmpPath -ErrorAction SilentlyContinue
            throw "Échec de compression de ffmpeg.exe.gz.tmp"
        }
        Move-Item -Force -Path $ffmpegGzTmpPath -Destination $ffmpegGzPath
        [System.IO.File]::WriteAllText($ffmpegStampPath, $ffmpegZipSha256, (New-Object System.Text.UTF8Encoding($false)))
    }

    $outExe = Join-Path $distDir "EchoDesktopAgent-Setup.exe"
    $env:CGO_ENABLED = "0"
    $env:GOOS = "windows"
    $env:GOARCH = "amd64"

    $buildDate = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    $ldflags = "-s -w -H=windowsgui -X echo-desktop-agent/internal/config.AgentVersion=$ver -X echo-desktop-agent/internal/config.AgentBuildDate=$buildDate"
    & go build -tags embed_ffmpeg -trimpath "-ldflags=$ldflags" -o $outExe ./cmd/echo-desktop-agent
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
