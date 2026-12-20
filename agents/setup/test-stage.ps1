# Exercise the file-only updater in a fresh temp directory. Never call the account setup scripts.
$ErrorActionPreference = 'Stop'
function Check-Stage($ok, $why) {
    if (-not $ok) { throw $why }
    Write-Output "ok  $why"
}
$root = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$source = "$root\src"
$installed = "$root\agent"
$state = "$root\state"
New-Item -ItemType Directory -Path $source,$installed,$state | Out-Null
Copy-Item -LiteralPath "$PSScriptRoot\stage-thinker.ps1" -Destination $source
$stage = "$source\stage-thinker.ps1"
foreach ($file in 'thinker.py','runtime.py','briefing.py','mind.py','schema.sql','wake-prompt.md','seed.md','thinker.json','backup_mind.py') {
    Set-Content -LiteralPath "$source\$file" -Value "old-$file"
}
& $stage -Root $root
Check-Stage ((Get-Content "$installed\thinker.json") -eq 'old-thinker.json') 'first setup can install the selected profile'
foreach ($file in 'thinker.py','briefing.py','seed.md','thinker.json','backup_mind.py') { Set-Content -LiteralPath "$source\$file" -Value "new-$file" }
$diff = & $stage -Root $root -Compare
Check-Stage ($diff -contains 'thinker.json differs' -and ($diff -join '') -notmatch 'old-|new-' -and (Get-Content "$installed\thinker.py") -eq 'old-thinker.py') 'comparison shows no values and makes no changes'
$refused = $false
try { & $stage -Root $root } catch { $refused = $true }
Check-Stage ($refused -and -not (Test-Path -LiteralPath "$state\mind.db")) 'absent database cannot cause an existing resident to be silently reseeded'
New-Item -ItemType File -Path "$state\mind.db" | Out-Null
$marker = New-Item -ItemType File -Path "$state\awake.lock"
$refused = $false
try { & $stage -Root $root } catch { $refused = $true }
Check-Stage ($refused -and (Get-Content "$installed\thinker.py") -eq 'old-thinker.py') 'wake in progress leaves files untouched'
Remove-Item -LiteralPath $marker.FullName
& $stage -Root $root
Check-Stage ((Get-Content "$installed\thinker.json") -eq 'old-thinker.json' -and (Get-Content "$installed\seed.md") -eq 'old-seed.md') 'routine update preserves both profile and seed'
$backup = Get-ChildItem -LiteralPath "$root\previous" -Recurse -Filter thinker.py
Check-Stage ((Get-Content $backup.FullName) -eq 'old-thinker.py' -and (Get-Content "$installed\thinker.py") -eq 'new-thinker.py' -and (Get-Content "$installed\briefing.py") -eq 'new-briefing.py' -and (Get-Content "$installed\backup_mind.py") -eq 'new-backup_mind.py') 'keeps prior runner and installs updated programs'
& $stage -Root $root -Reseed
Check-Stage ((Get-Content "$installed\seed.md") -eq 'new-seed.md' -and (Get-Content "$installed\thinker.json") -eq 'old-thinker.json') 'explicit reseed still preserves model settings'
Remove-Item -LiteralPath "$installed\thinker.json"
Set-Content -LiteralPath "$source\thinker.py" -Value "third-version"
$refused = $false
try { & $stage -Root $root } catch { $refused = $true }
Check-Stage ($refused -and (Get-Content "$installed\thinker.py") -eq 'new-thinker.py') 'missing installed profile blocks accidental replacement with an example'
