# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT DE DÉPLOIEMENT : ARCHITECTURE "ECHO V6 INFRASTRUCTURE"
# ==============================================================================
# VERSION : 7.0.0.1
# DATE    : 2027-01-01
# AUTHOR         : Wilfried BARNAVON
# ==============================================================================
#
# --- QUOI (WHAT) ---
# Ce script PowerShell automatise de façon idempotente l'infrastructure réseau
# hôte (vSwitch interne, passerelle, WinNAT, DNAT, pare-feu) et le déploiement
# d'une VM Ubuntu sur Hyper-V avec la stack ECHO via injection d'archive ZIP.
#
# --- POURQUOI (WHY) ---
# L'utilisation d'un vSwitch interne + NetNat isole la VM sur un réseau privé
# portable sur toute machine Windows 10/11, tout en utilisant un disque Seed
# (CIDATA, 256 Mo) pour injecter rapidement l'archive ZIP filtrée via .gitignore.
#
# --- COMMENT (HOW - ALGO) ---
# 1. PRE-FLIGHT : Vérifie que le fichier VERSION est présent et élève en Admin.
# 2. RESEAU HÔTE (Idempotent) : Configure vSwitch interne, passerelle, NetNat,
#    DNAT multi-VM safe et Pare-feu Windows (avec option d'IP dédiée externe).
# 3. PACKAGING (Si VM absente) :
#    - Zippe le dossier courant (Exclusions dynamiques via .gitignore)
#    - Monte un disque VHD temporaire (Seed 256 Mo) pour y copier le ZIP.
# 4. CLOUD-INIT : Génère un fichier 'user-data' configurant IP statique, outils
#    (Docker, yq, jq, linux-cloud-tools-virtual), echo-sync.sh et install-stack.sh.
# 5. HYPER-V : Crée la VM, calibre la QoS de stockage hors cache en 2^N et démarre.
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Used git archive (with recursive .NET ZipFile fallback excluding node_modules/build/.svelte-kit/.tmp_audit) so source.zip builds in seconds and stays under the 256MB CIDATA seed limit.
# 6.69.13.1: Switched default branch to dev_v7 and static VM IP to 192.168.118.101/24 for parallel V7 worktree testing.
# 6.59.3.1: Removed duplicated cloud-init runsc install (centralized fail-closed in install-stack.sh) and enforced pipefail around install-stack.sh | tee.
# 6.55.10.1: Added gVisor official APT repository and non-blocking runsc installation in cloud-init.
# 6.37.0.1: Added configurable $KeyboardLayout/$VmLocale/$VmTimezone cloud-init variables and switched CLI prompts/logs to English.

# --- CONFIGURATION RESEAU INTERNE & DNAT (HYPER-V) ---
$SwitchName = "ECHO-Internal"
$INTERNAL_SUBNET = "192.168.118.0/24"
$GATEWAY_IP = "192.168.118.254"
$STATIC_IP_CIDR = "192.168.118.101/24"
$VM_IP = $STATIC_IP_CIDR.Split('/')[0]
$DNS_SERVERS = "[86.54.11.100, 1.1.1.1, 8.8.8.8]"
$NAT_NAME = "ECHO-NAT"
$FW_RULE_NAME = "ECHO-DNAT-Services"
$ENABLE_DNAT = $false # Phase interne uniquement (sans BunkerWeb)
$DNAT_PORTS_TCP = @(22, 80, 443, 3000, 3001) + (8020..8024)
$EXTERNAL_DNAT_IP = ""    # Vide = suit automatiquement l'IP LAN de l'hote ; sinon IP dediee

$ISOPath = "D:\ISO\ubuntu-26.04.1-live-server-amd64-autoinstall.iso"
$VMPath = "D:\Virtual Machines"
$VHDSize = 60GB

# RAM de démarrage fixée à 8 Go
$RAMStartup = 8192MB

# --- CONFIGURATION BRANCHE ---
$BRANCHE = "dev_v7"
#$BRANCHE = "main"

# --- LOCALE, KEYBOARD & TIMEZONE (CLOUD-INIT) ---
$KeyboardLayout = "fr"
$VmLocale = "fr_FR.UTF-8"
$VmTimezone = "Europe/Paris"

function Pause-OnError {
  param([string]$Message)
  Write-Error "❌ CRITICAL ERROR: $Message"
  Write-Host "Press Enter to exit..." -ForegroundColor Red
  Read-Host
  Exit 1
}

# --- FONCTION UTILITAIRE : BENCHMARK DISQUE HORS-CACHE (8 Ko UNBUFFERED) ---
function Measure-DiskIOPS {
  param(
    [string]$TargetDir = "D:\Virtual Machines",
    [double]$DurationSec = 1.5,
    [int]$BlockSize = 8192
  )
  Write-Host "⏱️  Benchmarking uncached disk performance (8 KB WriteThrough)..." -ForegroundColor Cyan
  if (-not (Test-Path $TargetDir)) { New-Item -Path $TargetDir -ItemType Directory -Force | Out-Null }
  $TestFile = Join-Path $TargetDir "__echo_qos_bench_$([Guid]::NewGuid()).tmp"
  $Buffer = New-Object byte[] $BlockSize
  (New-Object Random).NextBytes($Buffer)
  
  $Count = 0
  $Sw = [System.Diagnostics.Stopwatch]::StartNew()
  try {
    $Fs = New-Object System.IO.FileStream($TestFile, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None, $BlockSize, [System.IO.FileOptions]::WriteThrough)
    while ($Sw.ElapsedMilliseconds -lt ($DurationSec * 1000)) {
      $Fs.Write($Buffer, 0, $BlockSize)
      $Count++
    }
    $Fs.Flush([bool]$true)
    $Fs.Close()
    $Fs.Dispose()
  }
  finally {
    $Sw.Stop()
    if (Test-Path $TestFile) { Remove-Item $TestFile -Force -ErrorAction SilentlyContinue }
  }
  
  $ElapsedSec = $Sw.ElapsedMilliseconds / 1000
  $MeasuredIOPS = if ($ElapsedSec -gt 0) { [math]::Round($Count / $ElapsedSec) } else { 5000 }
  $MeasuredThroughput = [math]::Round(($Count * $BlockSize) / (1MB * $ElapsedSec), 1)
  Write-Host "   📊 Raw measured performance: $MeasuredIOPS IOPS (~$MeasuredThroughput MB/s)" -ForegroundColor Green
  return [Math]::Max(1000, $MeasuredIOPS)
}

# --- FONCTION UTILITAIRE : INITIALISATION RESEAU INTERNE & DNAT HÔTE (IDEMPOTENT) ---
function Initialize-EchoHostNetwork {
  param(
    [string]$SwitchName,
    [string]$InternalSubnet,
    [string]$GatewayIP,
    [string]$VmIP,
    [string]$NatName,
    [string]$FwRuleName,
    [int[]]$DnatPortsTcp,
    [bool]$EnableDnat,
    [string]$ExternalDnatIP
  )

  Write-Host "🌐 Initializing host network infrastructure (vSwitch + WinNAT)..." -ForegroundColor Cyan

  # 1. Commutateur virtuel interne
  $existingSwitch = Get-VMSwitch -Name $SwitchName -ErrorAction SilentlyContinue
  if (-not $existingSwitch) {
    Write-Host "   🔨 Creating internal vSwitch '$SwitchName'..." -ForegroundColor Yellow
    New-VMSwitch -Name $SwitchName -SwitchType Internal | Out-Null
  }
  elseif ($existingSwitch.SwitchType -ne 'Internal') {
    throw "Switch '$SwitchName' already exists but is not of type Internal ($($existingSwitch.SwitchType))."
  }
  else {
    Write-Host "   ✅ Internal vSwitch '$SwitchName' already present." -ForegroundColor Green
  }

  # 2. IP Passerelle hôte sur le vSwitch interne + profil Private (autorise ICMP/diagnostic)
  $intAdapter = Get-NetAdapter -InterfaceAlias "vEthernet ($SwitchName)" -ErrorAction Stop
  if (-not (Get-NetIPAddress -InterfaceIndex $intAdapter.InterfaceIndex -AddressFamily IPv4 -IPAddress $GatewayIP -ErrorAction SilentlyContinue)) {
    Write-Host "   📌 Assigning host gateway IP: $GatewayIP/24" -ForegroundColor Yellow
    New-NetIPAddress -InterfaceIndex $intAdapter.InterfaceIndex -IPAddress $GatewayIP -PrefixLength 24 -ErrorAction Stop | Out-Null
  }
  else {
    Write-Host "   ✅ Host gateway $GatewayIP/24 already active." -ForegroundColor Green
  }
  Set-NetConnectionProfile -InterfaceIndex $intAdapter.InterfaceIndex -NetworkCategory Private -ErrorAction SilentlyContinue

  # 3. IP externe dédiée optionnelle (détection auto via route 0.0.0.0/0 si renseignée)
  if (-not [string]::IsNullOrWhiteSpace($ExternalDnatIP)) {
    $existingExtIP = Get-NetIPAddress -AddressFamily IPv4 -IPAddress $ExternalDnatIP -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($existingExtIP) {
      Write-Host "   ✅ Dedicated external IP $ExternalDnatIP already active on '$($existingExtIP.InterfaceAlias)'." -ForegroundColor Green
    }
    else {
      $defaultRoute = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
      Sort-Object RouteMetric | Select-Object -First 1
      if (-not $defaultRoute) {
        throw "Unable to detect active external network interface (0.0.0.0/0 route not found)."
      }
      $extIdx = $defaultRoute.InterfaceIndex
      $extAlias = $defaultRoute.InterfaceAlias
      $ipIf = Get-NetIPInterface -InterfaceIndex $extIdx -AddressFamily IPv4 -ErrorAction Stop
      $mainIPObj = Get-NetIPAddress -InterfaceIndex $extIdx -AddressFamily IPv4 -ErrorAction SilentlyContinue |
      Where-Object { $_.IPAddress -notlike "169.254.*" } | Select-Object -First 1
      $prefixLen = if ($mainIPObj) { [int]$mainIPObj.PrefixLength } else { 24 }

      if ($ipIf.Dhcp -eq 'Enabled') {
        if (-not $mainIPObj) {
          throw "Unable to capture current DHCP IP on '$extAlias' before adding '$ExternalDnatIP'."
        }
        $gw = $defaultRoute.NextHop
        $dnsList = (Get-DnsClientServerAddress -InterfaceIndex $extIdx -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses
        Write-Host "   📌 Switching '$extAlias' to static ($($mainIPObj.IPAddress)/$prefixLen) + secondary IP $ExternalDnatIP..." -ForegroundColor Yellow
        Set-NetIPInterface -InterfaceIndex $extIdx -AddressFamily IPv4 -Dhcp Disabled
        Remove-NetIPAddress -InterfaceIndex $extIdx -AddressFamily IPv4 -Confirm:$false -ErrorAction SilentlyContinue
        Remove-NetRoute -InterfaceIndex $extIdx -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -Confirm:$false -ErrorAction SilentlyContinue
        New-NetIPAddress -InterfaceIndex $extIdx -IPAddress $mainIPObj.IPAddress -PrefixLength $prefixLen -DefaultGateway $gw -ErrorAction Stop | Out-Null
        if ($dnsList -and $dnsList.Count -gt 0) {
          Set-DnsClientServerAddress -InterfaceIndex $extIdx -ServerAddresses $dnsList
        }
      }
      else {
        Write-Host "   📌 Adding secondary IP $ExternalDnatIP/$prefixLen on '$extAlias'..." -ForegroundColor Yellow
      }
      New-NetIPAddress -InterfaceIndex $extIdx -IPAddress $ExternalDnatIP -PrefixLength $prefixLen -SkipAsSource $true -ErrorAction Stop | Out-Null
    }
  }

  # 4. NetNat (SNAT sortant - un seul objet NetNat autorisé par hôte Windows)
  $existingNat = Get-NetNat | Where-Object { $_.InternalIPInterfaceAddressPrefix -eq $InternalSubnet } | Select-Object -First 1
  if ($existingNat) {
    $activeNatName = $existingNat.Name
    Write-Host "   ✅ NetNat '$activeNatName' already active for $InternalSubnet." -ForegroundColor Green
  }
  else {
    $otherNats = @(Get-NetNat -ErrorAction SilentlyContinue)
    if ($otherNats.Count -gt 0) {
      Write-Warning "⚠️  Windows allows only one NetNat. Existing detected: '$($otherNats[0].Name)' ($($otherNats[0].InternalIPInterfaceAddressPrefix))."
      $confirm = Read-Host "Replace this existing NetNat with '$NatName' ($InternalSubnet)? (y/N)"
      if ($confirm -notmatch '^[yY]$') {
        throw "Conflicting NetNat kept by user choice."
      }
      $otherNats | Remove-NetNat -Confirm:$false
    }
    New-NetNat -Name $NatName -InternalIPInterfaceAddressPrefix $InternalSubnet -ErrorAction Stop | Out-Null
    $activeNatName = $NatName
    Write-Host "   ✅ NetNat '$activeNatName' created ($InternalSubnet)." -ForegroundColor Green
  }

  # 5. Mappings DNAT & Pare-feu Windows (protégé contre l'écrasement multi-VM)
  if ($EnableDnat) {
    Write-Host "   🔀 Checking DNAT port mappings (0.0.0.0 -> $VmIP)..." -ForegroundColor Cyan
    $existingMappings = @(Get-NetNatStaticMapping -NatName $activeNatName -ErrorAction SilentlyContinue)
    foreach ($port in $DnatPortsTcp) {
      $currentMap = $existingMappings | Where-Object { $_.ExternalPort -eq $port -and $_.Protocol -eq 'TCP' } | Select-Object -First 1
      if ($currentMap) {
        if ($currentMap.InternalIPAddress -eq $VmIP -and $currentMap.InternalPort -eq $port -and $currentMap.ExternalIPAddress -eq "0.0.0.0") {
          continue
        }
        elseif ($currentMap.InternalIPAddress -ne $VmIP) {
          Write-Warning "   ⚠️  TCP port $port already mapped to another VM ($($currentMap.InternalIPAddress)), preserved (multi-VM anti-collision)."
          continue
        }
        else {
          $currentMap | Remove-NetNatStaticMapping -Confirm:$false -ErrorAction SilentlyContinue
        }
      }
      Add-NetNatStaticMapping -NatName $activeNatName -Protocol TCP `
        -ExternalIPAddress "0.0.0.0" -ExternalPort $port `
        -InternalIPAddress $VmIP -InternalPort $port -ErrorAction Stop | Out-Null
      Write-Host "      + TCP $port : 0.0.0.0:$port -> ${VmIP}:$port" -ForegroundColor Gray
    }
    Write-Host "   ✅ DNAT port mappings verified." -ForegroundColor Green

    $targetLocalAddr = if ([string]::IsNullOrWhiteSpace($ExternalDnatIP)) { "Any" } else { $ExternalDnatIP }
    $fwRule = Get-NetFirewallRule -Name $FwRuleName -ErrorAction SilentlyContinue
    $fwNeedsUpdate = $true
    if ($fwRule) {
      $addrFilter = $fwRule | Get-NetFirewallAddressFilter
      $portFilter = $fwRule | Get-NetFirewallPortFilter
      $expectedPorts = ($DnatPortsTcp | ForEach-Object { [string]$_ } | Sort-Object) -join ","
      $actualPorts = ($portFilter.LocalPort | ForEach-Object { [string]$_ } | Sort-Object) -join ","
      if ($addrFilter.LocalAddress -eq $targetLocalAddr -and $actualPorts -eq $expectedPorts -and $fwRule.Enabled -eq 'True') {
        $fwNeedsUpdate = $false
      }
    }
    if ($fwNeedsUpdate) {
      if ($fwRule) { Remove-NetFirewallRule -Name $FwRuleName -ErrorAction SilentlyContinue }
      New-NetFirewallRule -Name $FwRuleName -DisplayName "ECHO DNAT Inbound Services" `
        -Direction Inbound -Protocol TCP -LocalAddress $targetLocalAddr -LocalPort $DnatPortsTcp -Profile Any -Action Allow | Out-Null
      Write-Host "   🛡️  Firewall rule '$FwRuleName' applied (LocalAddress: $targetLocalAddr)." -ForegroundColor Green
    }
    else {
      Write-Host "   ✅ Firewall rule '$FwRuleName' already compliant." -ForegroundColor Green
    }
  }
  else {
    Write-Host "   ℹ️  DNAT disabled (`$ENABLE_DNAT = `$false): VM reachable on internal network $VmIP." -ForegroundColor Gray
  }
}

function Show-EchoAccessSummary {
  param(
    [string]$VmIP,
    [string]$ExternalDnatIP,
    [bool]$EnableDnat
  )
  Write-Host "`n📡 ECHO Access:" -ForegroundColor Cyan
  Write-Host "   • From this Windows host : http://${VmIP}:3000  (Admin: http://${VmIP}:3001 | SSH: ssh echo@$VmIP)"
  if ($EnableDnat) {
    $lanTarget = $ExternalDnatIP
    if ([string]::IsNullOrWhiteSpace($lanTarget)) {
      $defaultRoute = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
      Sort-Object RouteMetric | Select-Object -First 1
      if ($defaultRoute) {
        $lanTarget = (Get-NetIPAddress -InterfaceIndex $defaultRoute.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object { $_.SkipAsSource -eq $false -and $_.IPAddress -notlike "169.254.*" } | Select-Object -First 1).IPAddress
      }
    }
    if ($lanTarget) {
      Write-Host "   • From LAN / Router      : https://$lanTarget  (or http://${lanTarget}:3000)"
    }
  }
}

# --- 1. INITIALISATION & VERSIONING ---
$SCRIPT_VERSION = "7.0.0.1"
$ScriptDir = $PSScriptRoot
Set-Location -Path $ScriptDir
$VersionFile = "$ScriptDir\VERSION"

Write-Host "🚀 ECHO INFRASTRUCTURE DEPLOYER [Script v$SCRIPT_VERSION]" -ForegroundColor Cyan
Write-Host "==========================================================" 

# Vérification Stricte du Fichier VERSION
if (-not (Test-Path $VersionFile)) {
  Pause-OnError "'VERSION' file not found at root ($VersionFile). Required for the stack."
}

# Lecture et Nettoyage de la version
$RAW_VERSION = (Get-Content -Path $VersionFile -Raw).Trim()
$ECHO_VERSION = $RAW_VERSION -replace "^v", ""

if ($ECHO_VERSION -notmatch "^\d+\.\d+\.\d+") {
  Write-Warning "⚠️  Unexpected version format detected: $ECHO_VERSION (Expected: X.Y.Z)"
}

Write-Host "📦 Stack Target    : v$ECHO_VERSION" -ForegroundColor Green
Write-Host "🌿 Target Branch   : $BRANCHE" -ForegroundColor Green

# --- 2. CONFIGURATION VM DYNAMIQUE ---
$VMName = "ECHO-v$ECHO_VERSION-$BRANCHE"
$VHDPath = "$VMPath\Virtual Hard Drives\$VMName.vhdx"
$SeedPath = "$VMPath\Virtual Hard Drives\$VMName-seed.vhdx"

Write-Host "🖥️   VM Name         : $VMName" -ForegroundColor Yellow

$AutoUser = "echo"
$AppPassword = "password"
$MajorVersion = ($ECHO_VERSION -split '\.')[0]
$NormalizedBranch = ($BRANCHE.ToLower() -replace '[_\.\s]+', '-').Trim('-')
$AutoHostname = "echo-v$MajorVersion-$NormalizedBranch"

# Hash sha512crypt réel et valide pour le mot de passe "password" (sel: saltsalt)
$HashPassword = '$6$saltsalt$qFmFH.bQmmtXzyBY0s9v7Oicd2z4XSIecDzlB5KiA2/jctKu9YterLp8wwnSq.qc.eoxqOmSuNp2xS0ktL3nh/.'

# --- 3. AUTO-ELEVATION ADMIN ---
if (!([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Start-Process powershell.exe -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`"" -Verb RunAs
  Exit
}

# --- 3B. INFRASTRUCTURE RESEAU HÔTE (IDEMPOTENT) ---
try {
  Initialize-EchoHostNetwork `
    -SwitchName $SwitchName `
    -InternalSubnet $INTERNAL_SUBNET `
    -GatewayIP $GATEWAY_IP `
    -VmIP $VM_IP `
    -NatName $NAT_NAME `
    -FwRuleName $FW_RULE_NAME `
    -DnatPortsTcp $DNAT_PORTS_TCP `
    -EnableDnat $ENABLE_DNAT `
    -ExternalDnatIP $EXTERNAL_DNAT_IP
}
catch {
  Pause-OnError "Host network configuration failed: $_"
}

# --- 3C. VERIFICATION IDEMPOTENTE DE LA VM ---
$existingVM = Get-VM -Name $VMName -ErrorAction SilentlyContinue
if ($existingVM) {
  Write-Host "✅ VM '$VMName' already exists. Synchronizing network switch..." -ForegroundColor Green
  Get-VMNetworkAdapter -VMName $VMName | Where-Object { $_.SwitchName -ne $SwitchName } | ForEach-Object {
    $_ | Connect-VMNetworkAdapter -SwitchName $SwitchName
    Write-Host "   🔌 Network adapter reconnected to '$SwitchName'." -ForegroundColor Cyan
  }
  Show-EchoAccessSummary -VmIP $VM_IP -ExternalDnatIP $EXTERNAL_DNAT_IP -EnableDnat $ENABLE_DNAT
  Exit 0
}

# --- 4. PREPARATION ET ENCODAGE DU PACK SOURCE (ZIP) ---
Write-Host "📦 Creating source archive..." -ForegroundColor Cyan

$TempZipPath = "$env:TEMP\echo-framework-source-$([Guid]::NewGuid()).zip"

try {
  # Fast path: git archive on a clean repo/worktree (respects .gitignore recursively, POSIX '/' paths, ~2s)
  $UsedGitArchive = $false
  if (Get-Command git -ErrorAction SilentlyContinue) {
    $IsGitRepo = (& git -C $ScriptDir rev-parse --is-inside-work-tree 2>$null)
    if ($LASTEXITCODE -eq 0 -and "$IsGitRepo".Trim() -eq "true") {
      $DirtyFiles = (& git -C $ScriptDir status --porcelain 2>$null)
      if ($LASTEXITCODE -eq 0 -and -not $DirtyFiles) {
        & git -C $ScriptDir archive --format=zip --output="$TempZipPath" HEAD
        if ($LASTEXITCODE -eq 0 -and (Test-Path $TempZipPath)) {
          $UsedGitArchive = $true
        }
      }
    }
  }

  if (-not $UsedGitArchive) {
    # Fallback (dirty working tree or non-git source): recursive .NET ZipFile excluding heavy/ignored folders
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $ExcludedDirs = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($d in @(".git", ".tmp_audit", ".idea", ".venv", ".venv_functional", ".svelte-kit", "node_modules", "build", "dist", "__pycache__", "tmp")) {
      [void]$ExcludedDirs.Add($d)
    }
    $ExcludedFilePatterns = @("*.zip", "*.pyc", "deploy-*.ps1")
    $RootResolved = (Resolve-Path $ScriptDir).Path.TrimEnd('\', '/')
    $ZipArchive = [System.IO.Compression.ZipFile]::Open($TempZipPath, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
      $Stack = [System.Collections.Generic.Stack[string]]::new()
      $Stack.Push($RootResolved)
      while ($Stack.Count -gt 0) {
        $CurrentDir = $Stack.Pop()
        foreach ($SubDir in [System.IO.Directory]::GetDirectories($CurrentDir)) {
          $DirName = [System.IO.Path]::GetFileName($SubDir)
          if (-not $ExcludedDirs.Contains($DirName)) {
            $Stack.Push($SubDir)
          }
        }
        foreach ($FilePath in [System.IO.Directory]::GetFiles($CurrentDir)) {
          $FileName = [System.IO.Path]::GetFileName($FilePath)
          $Skip = $false
          foreach ($Pat in $ExcludedFilePatterns) {
            if ($FileName -like $Pat) { $Skip = $true; break }
          }
          if ($Skip) { continue }
          $RelPath = $FilePath.Substring($RootResolved.Length + 1).Replace('\', '/')
          [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $ZipArchive, $FilePath, $RelPath, [System.IO.Compression.CompressionLevel]::Optimal
          )
        }
      }
    }
    finally {
      $ZipArchive.Dispose()
    }
  }

  if (-not (Test-Path $TempZipPath)) { throw "ZIP file was not created." }

  $ZipSize = (Get-Item $TempZipPath).Length / 1MB
  $ZipMode = if ($UsedGitArchive) { "git archive" } else { "recursive filter" }
  Write-Host "   ✅ Archive created ($ZipMode): $([Math]::Round($ZipSize, 2)) MB"
  if ($ZipSize -ge 245) {
    throw "Archive size ($([Math]::Round($ZipSize, 2)) MB) exceeds the 256 MB CIDATA seed disk capacity."
  }

  # On ne fait plus d'encodage Base64 ici car le YAML rejette les lignes trop longues.
  # Le ZIP sera copié directement sur le disque Seed (CIDATA).
}
catch {
  Pause-OnError "Failed to create ZIP archive: $_"
}

# --- 5. GENERATION BLOC WRITE_FILES (CLOUD-INIT) ---
$WriteFilesBlock = ""

# Traçabilité du Script de Déploiement
$ScriptVerContent = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($SCRIPT_VERSION))
$WriteFilesBlock += "      - path: /opt/ECHO/echo_deploy_script_version`n"
$WriteFilesBlock += "        permissions: '0444'`n"
$WriteFilesBlock += "        encoding: b64`n"
$WriteFilesBlock += "        content: $ScriptVerContent`n"

# Injection de la BRANCHE (Requis par echo-sync.sh)
$BrancheContent = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($BRANCHE))
$WriteFilesBlock += "      - path: /opt/ECHO/ECHO_BRANCH`n"
$WriteFilesBlock += "        permissions: '0644'`n"
$WriteFilesBlock += "        encoding: b64`n"
$WriteFilesBlock += "        content: $BrancheContent`n"

# --- 6. GENERATION FICHIER USER-DATA ---
$UserData = @"
#cloud-config
autoinstall:
  version: 1
  locale: $VmLocale
  keyboard:
    layout: $KeyboardLayout
  timezone: $VmTimezone
  identity:
    hostname: $AutoHostname
    password: '$HashPassword'
    username: $AutoUser
  ssh:
    install-server: yes
    allow-pw: yes
  network:
    version: 2
    ethernets:
      eth0:
        dhcp4: no
        addresses: [$STATIC_IP_CIDR]
        nameservers:
          addresses: $DNS_SERVERS
        routes:
          - to: default
            via: $GATEWAY_IP
  storage:
    layout:
      name: direct
  late-commands:
    - echo '${AutoUser}:${AppPassword}' | chroot /target chpasswd
  user-data:
    package_update: true
    packages:
      - unzip
      - curl
      - git
      - jq
      - chrony
      - apt-transport-https
      - ca-certificates
      - gnupg
      - docker.io
      - docker-compose-v2
      - docker-buildx
      - linux-cloud-tools-virtual
    write_files:
      - path: /etc/chrony/conf.d/hyperv.conf
        content: |
          refclock PHC /dev/ptp0 poll 3 dpoll -2 offset 0

$WriteFilesBlock
    runcmd:
      # --- PREPARATION OUTILS ---
      - "systemctl enable --now docker"
      - "wget https://github.com/mikefarah/yq/releases/download/v4.40.5/yq_linux_amd64 -O /usr/local/bin/yq && chmod +x /usr/local/bin/yq"

      # --- EXTRACTION ET DEPLOIEMENT ---
      # 1. Préparation du dossier source et récupération du ZIP depuis le disque Seed
      - "mkdir -p /opt/ECHO/source"
      - "mkdir -p /mnt/cidata && mount /dev/disk/by-label/CIDATA /mnt/cidata"
      - "cp /mnt/cidata/source.zip /opt/ECHO/source/source.zip"
      - "umount /mnt/cidata"

      # 2. Décompression de l'archive
      - "unzip -o /opt/ECHO/source/source.zip -d /opt/ECHO/source"

      # 3. Suppression de l'archive (GAIN PLACE)
      - "rm /opt/ECHO/source/source.zip"

      # 4. Préparation du script de synchro
      - "chmod +x /opt/ECHO/source/00-echo-scripts/echo-sync.sh"

      # 5. Lancement de la Synchro en mode LOCAL-ONLY (Pas de git clone)
      #    Cela va distribuer les fichiers de /opt/ECHO/source vers /opt/ECHO/echo-scripts, etc.
      - "/opt/ECHO/source/00-echo-scripts/echo-sync.sh --local-only"

      # 7. Lancement Installation de la Stack avec journalisation temps réel
      - "bash -o pipefail -c 'bash /opt/ECHO/echo-scripts/install-stack.sh 2>&1 | tee /opt/ECHO/install.log'"
"@

# --- 7. CREATION DISQUES & VM (HYPER-V) ---
if (-not (Test-Path $VMPath)) { New-Item -Path $VMPath -ItemType Directory | Out-Null }
if (-not (Test-Path "$VMPath\Virtual Hard Drives")) { New-Item -Path "$VMPath\Virtual Hard Drives" -ItemType Directory | Out-Null }

# Création VHD Principal
if (-not (Test-Path $VHDPath)) {
  New-VHD -Path $VHDPath -SizeBytes $VHDSize -Dynamic | Out-Null
}

# Création Disque Seed (ISO Cloud-Init)
if (Test-Path $SeedPath) { Remove-Item $SeedPath -Force }
New-VHD -Path $SeedPath -SizeBytes 256MB -Dynamic | Out-Null
$Disk = Mount-VHD -Path $SeedPath -Passthru | Get-Disk
Initialize-Disk -Number $Disk.Number -PartitionStyle MBR
$Partition = New-Partition -DiskNumber $Disk.Number -UseMaximumSize -AssignDriveLetter
Format-Volume -DriveLetter $Partition.DriveLetter -FileSystem FAT32 -NewFileSystemLabel "CIDATA" -Confirm:$false
$DriveLetter = "$($Partition.DriveLetter):\"

# Écriture des fichiers Cloud-Init sur le disque Seed (UTF-8 NO BOM + LF pour Linux)
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText("${DriveLetter}user-data", ($UserData -replace "`r`n", "`n"), $Utf8NoBom)
New-Item -Path "${DriveLetter}meta-data" -ItemType File | Out-Null
New-Item -Path "${DriveLetter}vendor-data" -ItemType File | Out-Null

# Copie de l'archive ZIP directement sur le disque Seed
Copy-Item -Path $TempZipPath -Destination "${DriveLetter}source.zip" -Force
Write-Host "   📦 Archive source.zip copied to Seed disk."

Start-Sleep -Seconds 2
Dismount-VHD -Path $SeedPath

# Construction VM (exécutée uniquement si la VM n'existait pas à l'étape 3C)
Write-Host "🔨 Creating Hyper-V VM: $VMName"

New-VM -Name $VMName -MemoryStartupBytes $RAMStartup -Generation 2 -SwitchName $SwitchName -NoVHD

# Les 3 niveaux mémoire fixés à 8192 Mo et snapshots automatiques désactivés
Set-VM -Name $VMName -DynamicMemory -MemoryMinimumBytes 8192MB -MemoryMaximumBytes 8192MB -ProcessorCount 4 -AutomaticCheckpointsEnabled $false
Set-VMMemory -VMName $VMName -Priority 50
Get-VMIntegrationService -VMName $VMName | Where-Object { $_.Name -match "Guest|invit" } | Enable-VMIntegrationService
Set-VMFirmware -VMName $VMName -EnableSecureBoot Off

Add-VMDvdDrive -VMName $VMName -Path $ISOPath
Add-VMHardDiskDrive -VMName $VMName -Path $VHDPath
Add-VMHardDiskDrive -VMName $VMName -Path $SeedPath

# Benchmark I/O hors-cache et bridage QoS VHD à 66% plafonné en puissance de 2 (2^n)
$MeasuredIOPS = Measure-DiskIOPS -TargetDir $VMPath -DurationSec 1.5
$RawTarget = $MeasuredIOPS * 0.66

# Calcul du palier en puissance de 2 (Floor garantit que la VM ne dépasse pas les 66% alloués)
$Power = [math]::Floor([math]::Log($RawTarget, 2))
$PowerClamped = [math]::Min(16, [math]::Max(9, $Power)) # Bornes de sécurité : 512 (2^9) à 65536 (2^16)
$TargetIOPS = [int][math]::Pow(2, $PowerClamped)
$EffectiveRatio = [math]::Round(($TargetIOPS / $MeasuredIOPS) * 100, 1)

Write-Host "   🛡️  Disk QoS: Ceiling set to $TargetIOPS IOPS (2^$PowerClamped, effective ratio: $EffectiveRatio% of measured capacity)" -ForegroundColor Yellow
(Get-VMHardDiskDrive -VMName $VMName | Where-Object { $_.Path -eq $VHDPath }) | Set-VMHardDiskDrive -MaximumIOPS $TargetIOPS

Set-VMFirmware -VMName $VMName -FirstBootDevice (Get-VMDvdDrive -VMName $VMName)

Write-Host "✅ VM ready! Starting..."
Start-VM -Name $VMName

if (Test-Path $TempZipPath) { Remove-Item $TempZipPath -Force }

Show-EchoAccessSummary -VmIP $VM_IP -ExternalDnatIP $EXTERNAL_DNAT_IP -EnableDnat $ENABLE_DNAT
Start-Process -FilePath "vmconnect.exe" -ArgumentList "localhost $VMName"
