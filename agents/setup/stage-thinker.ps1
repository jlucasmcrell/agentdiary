# Shared by Titan and Quill. Run from the prepared source directory.
param([Parameter(Mandatory)][string]$Root, [switch]$Compare, [switch]$Reseed)
$ErrorActionPreference = 'Stop'
$program = Join-Path $Root 'agent'
$stateDir = Join-Path $Root 'state'
$files = @('thinker.py', 'runtime.py', 'briefing.py', 'mind.py', 'schema.sql', 'wake-prompt.md', 'seed.md', 'thinker.json')
if (Test-Path -LiteralPath "$PSScriptRoot\backup_mind.py") { $files += 'backup_mind.py' }
if ($Compare) {
    foreach ($file in $files) {
        $active = Join-Path $program $file
        $incoming = Join-Path $PSScriptRoot $file
        $status = if (-not (Test-Path -LiteralPath $active -PathType Leaf)) { 'absent' }
                  elseif (-not (Test-Path -LiteralPath $incoming -PathType Leaf)) { 'installed only' }
                  elseif ((Get-FileHash -LiteralPath $active).Hash -eq (Get-FileHash -LiteralPath $incoming).Hash) { 'matches' }
                  else { 'differs' }
        "$file $status"
    }
    return
}
# Thinker takes a non-blocking lock on this same byte before starting a wake.
$guard = [IO.File]::Open("$stateDir\wake.guard", 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
try {
    $guard.Lock(0,1)
    if (Test-Path -LiteralPath "$stateDir\awake.lock") { throw 'Resident is awake or has an unresolved wake marker' }
    $existing = (Test-Path -LiteralPath "$stateDir\mind.db") -or (Test-Path -LiteralPath "$program\thinker.py")
    if ($existing -and -not (Test-Path -LiteralPath "$stateDir\mind.db" -PathType Leaf)) {
        throw 'The installed mind database is missing. Check the resident state before updating.'
    }
    $replace = foreach ($file in $files) {
        if ($file -eq 'thinker.json' -or ($file -eq 'seed.md' -and -not $Reseed)) {
            if (Test-Path -LiteralPath "$program\$file" -PathType Leaf) { continue }
            if ($existing) { throw "Missing active $file. Preserve the resident profile before updating." }
        }
        if (-not (Test-Path -LiteralPath "$PSScriptRoot\$file" -PathType Leaf)) { throw "Incomplete runner set. Missing $file" }
        $file
    }
    $previous = Join-Path "$Root\previous" (Get-Date -Format 'yyyyMMdd-HHmmss-fffffff')
    New-Item -ItemType Directory -Path $previous | Out-Null
    foreach ($file in $replace) {
        if (Test-Path -LiteralPath "$program\$file") {
            Copy-Item -LiteralPath "$program\$file" -Destination $previous
        }
    }
    try {
        foreach ($file in $replace) {
            Copy-Item -LiteralPath "$PSScriptRoot\$file" -Destination $program -Force
        }
    } catch {
        foreach ($file in $replace) {
            if (Test-Path -LiteralPath "$previous\$file") { Copy-Item -LiteralPath "$previous\$file" -Destination $program -Force }
        }
        throw
    }
} finally {
    $guard.Dispose()
}
