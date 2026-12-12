param(
    [string]$BlenderVersion = "",
    [switch]$SkipEnable
)

$ErrorActionPreference = "Stop"

$running = Get-Process blender, krita -ErrorAction SilentlyContinue
if ($running) {
    $names = ($running | Select-Object -ExpandProperty ProcessName -Unique) -join ", "
    Write-Error "Close running app(s) before running install.ps1: $names"
    exit 1
}

$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

function Set-DirectoryJunction {
    param(
        [Parameter(Mandatory = $true)][string]$LinkPath,
        [Parameter(Mandatory = $true)][string]$TargetPath
    )

    if (-not (Test-Path -LiteralPath $TargetPath)) {
        throw "Target path does not exist: $TargetPath"
    }

    $parent = Split-Path -Parent $LinkPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }

    if (Test-Path -LiteralPath $LinkPath) {
        $item = Get-Item -LiteralPath $LinkPath -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            [System.IO.Directory]::Delete($LinkPath)
        } else {
            $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
            $backup = $LinkPath + ".bak." + $stamp
            Move-Item -LiteralPath $LinkPath -Destination $backup -Force
            Write-Output "Backed up existing folder: $LinkPath -> $backup"
        }
    }

    New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath | Out-Null
}

function Resolve-BlenderVersion {
    param([string]$Requested)

    if ($Requested) {
        return $Requested
    }

    $blenderRoot = Join-Path $env:APPDATA "Blender Foundation\Blender"
    if (-not (Test-Path -LiteralPath $blenderRoot)) {
        throw "Blender config directory not found: $blenderRoot"
    }

    $versions = Get-ChildItem -LiteralPath $blenderRoot -Directory | Where-Object {
        $_.Name -match '^\d+\.\d+$'
    } | Sort-Object { [version]$_.Name } -Descending

    if (-not $versions) {
        throw "No Blender X.Y version folder found under $blenderRoot"
    }

    return $versions[0].Name
}

function Find-BlenderExe {
    param([string]$Version)

    $candidates = @(
        ("C:\Program Files\Blender Foundation\Blender " + $Version + "\blender.exe"),
        "C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"
    )
    $cmd = Get-Command blender -ErrorAction SilentlyContinue
    if ($cmd) {
        $candidates += $cmd.Source
    }

    foreach ($candidate in $candidates) {
        if (-not (Test-Path -LiteralPath $candidate)) {
            continue
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $verOut = & $candidate --version 2>&1
        $ErrorActionPreference = $prevEap
        if ($LASTEXITCODE -eq 0 -and (($verOut -join " ") -match ("Blender\s+" + [regex]::Escape($Version) + "(\.|\s|$)"))) {
            return $candidate
        }
    }

    return $null
}

function Enable-KritaPlugin {
    $kritarc = Join-Path $env:LOCALAPPDATA "kritarc"
    if (-not (Test-Path -LiteralPath $kritarc)) {
        Write-Warning "kritarc not found at $kritarc; enable KritaBlenderLink in Krita Python Plugin Manager."
        return "skipped (missing kritarc)"
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $raw = [System.IO.File]::ReadAllText($kritarc, $utf8NoBom)

    if ($raw -match '(?ms)^\[python\]\r?\n(.*?)(?=^\[|\z)') {
        $sectionBody = $Matches[1]
        if ($sectionBody -match '(?m)^enable_KritaBlenderLink\s*=\s*true\s*$') {
            return "already enabled"
        }
        if ($sectionBody -match '(?m)^enable_KritaBlenderLink\s*=') {
            $updatedSection = [regex]::Replace($Matches[0], '(?m)^enable_KritaBlenderLink\s*=.*$', 'enable_KritaBlenderLink=true')
            $raw = $raw.Replace($Matches[0], $updatedSection)
        } else {
            $eol = if ($raw.Contains("`r`n")) { "`r`n" } else { "`n" }
            $raw = [regex]::Replace($raw, '(?m)^(\[python\]\r?\n)', ('$1enable_KritaBlenderLink=true' + $eol), 1)
        }
        [System.IO.File]::WriteAllText($kritarc, $raw, $utf8NoBom)
        return "enabled in existing [python] section"
    }

    $eol = if ($raw.Contains("`r`n")) { "`r`n" } else { "`n" }
    $prefix = if ($raw.Length -eq 0 -or $raw.EndsWith("`n")) { $eol } else { $eol + $eol }
    [System.IO.File]::AppendAllText($kritarc, ($prefix + "[python]" + $eol + "enable_KritaBlenderLink=true" + $eol), $utf8NoBom)
    return "enabled in new [python] section"
}

function Enable-BlenderAddon {
    param([string]$BlenderExe)

    if (-not $BlenderExe) {
        Write-Warning "blender.exe not found; enable 'Blender Krita link' in Edit > Preferences > Add-ons."
        return "skipped (blender.exe not found)"
    }

    $py = "import bpy; mod='BlenderKritaLink'; already=(mod in bpy.context.preferences.addons); " +
          "bpy.ops.preferences.addon_enable(module=mod) if not already else None; " +
          "bpy.ops.wm.save_userpref() if not already else None; " +
          "print('BKL_STATUS=' + ('already_enabled' if already else 'enabled'))"

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $output = & $BlenderExe --background --python-expr $py 2>&1
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($exitCode -ne 0) {
        $output | ForEach-Object { Write-Host $_ }
        throw "Blender addon enable failed with exit code $exitCode"
    }

    $statusLine = $output | Where-Object { $_ -match '^BKL_STATUS=' } | Select-Object -Last 1
    if ($statusLine -eq 'BKL_STATUS=already_enabled') {
        return "already enabled"
    }
    return "enabled and saved userpref"
}

$resolvedVersion = Resolve-BlenderVersion -Requested $BlenderVersion

$blenderAddonSrc = Join-Path $repoRoot "BlenderKritaLink"
$blenderAddonDst = Join-Path $env:APPDATA ("Blender Foundation\Blender\" + $resolvedVersion + "\scripts\addons\BlenderKritaLink")

$kritaModSrc = Join-Path $repoRoot "KritaBlenderLink"
$kritaPykritaDir = Join-Path $env:APPDATA "krita\pykrita"
$kritaModDst = Join-Path $kritaPykritaDir "KritaBlenderLink"
$kritaDesktopSrc = Join-Path $repoRoot "KritaBlenderLink.desktop"
$kritaDesktopDst = Join-Path $kritaPykritaDir "KritaBlenderLink.desktop"
$kritaActionsDir = Join-Path $env:APPDATA "krita\actions"
$kritaActionSrc = Join-Path $repoRoot "KritaBlenderLink\actions\KritaBlenderLink.action"
$kritaActionDst = Join-Path $kritaActionsDir "KritaBlenderLink.action"

Set-DirectoryJunction -LinkPath $blenderAddonDst -TargetPath $blenderAddonSrc
Set-DirectoryJunction -LinkPath $kritaModDst -TargetPath $kritaModSrc

New-Item -ItemType Directory -Force -Path $kritaPykritaDir, $kritaActionsDir | Out-Null
Copy-Item -LiteralPath $kritaDesktopSrc -Destination $kritaDesktopDst -Force
Copy-Item -LiteralPath $kritaActionSrc -Destination $kritaActionDst -Force

$kritaStatus = "skipped (-SkipEnable)"
$blenderStatus = "skipped (-SkipEnable)"
if (-not $SkipEnable) {
    $kritaStatus = Enable-KritaPlugin
    $blenderExe = Find-BlenderExe -Version $resolvedVersion
    $blenderStatus = Enable-BlenderAddon -BlenderExe $blenderExe
}

Write-Output "Installed junctions from: $repoRoot"
Write-Output "  Blender ($resolvedVersion): $blenderAddonDst -> $blenderAddonSrc ($blenderStatus)"
Write-Output "  Krita module:   $kritaModDst -> $kritaModSrc ($kritaStatus)"
Write-Output "  Krita desktop:  $kritaDesktopDst"
Write-Output "  Krita action:   $kritaActionDst"
