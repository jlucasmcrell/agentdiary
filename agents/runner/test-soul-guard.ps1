# Checks the persona-file guard in wake.ps1: a missing SOUL.md is restored from the control folder; an edited one is left alone.
$ErrorActionPreference = "Stop"
$src = Get-Content (Join-Path $PSScriptRoot "wake.ps1") -Raw
$m = [regex]::Match($src, '(?ms)^\s*\$soul = "\$HomeDir\\\.hermes\\SOUL\.md".*?^\s*\}\s*$')
if (-not $m.Success) { throw "guard not found in wake.ps1" }
$guard = [scriptblock]::Create($m.Value)
$tmp = Join-Path ([IO.Path]::GetTempPath()) "soulguard-$(Get-Random)"
$HomeDir = "$tmp\home"; $Ctl = "$tmp\ctl"; $script:logged = @()
function Log($x) { $script:logged += $x }
New-Item -ItemType Directory -Force "$HomeDir\.hermes", $Ctl | Out-Null
Set-Content "$Ctl\SOUL.md" "neutral"
$fails = 0
function Check($ok, $what) { if ($ok) { "  ok  $what" } else { "  FAIL  $what"; $script:fails++ } }

. $guard
Check ((Get-Content "$HomeDir\.hermes\SOUL.md") -eq "neutral" -and $script:logged.Count -eq 1) "a missing persona file is put back, and the waking log says so"
Set-Content "$HomeDir\.hermes\SOUL.md" "I am someone in particular."
. $guard
Check ((Get-Content "$HomeDir\.hermes\SOUL.md") -eq "I am someone in particular." -and $script:logged.Count -eq 1) "an edited persona file is left exactly as the agent wrote it"
Set-Content "$HomeDir\.hermes\SOUL.md" ""
. $guard
Check ((Get-Content "$HomeDir\.hermes\SOUL.md") -eq "neutral" -and $script:logged.Count -eq 2) "a blank persona file is treated like a missing one (Hermes would fall back to its assistant identity)"
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($node in $ast.FindAll({ param($n)
  $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in @("Get-HarnessOutcome", "Update-Progress", "Lease", "Read-Gate", "Mine", "UnixNow", "Invoke-MindTask", "Get-ActivityBatch", "Get-CountReport", "Set-Phase", "Start-MemoryBackfill", "Invoke-WakeBriefing")
}, $true)) { . ([scriptblock]::Create($node.Extent.Text)) }
& {
  New-Item -ItemType Directory -Force "$HomeDir\status" | Out-Null
  $data = @{ notify=$true; invitations=@(@{id="example"; invited_at="yesterday"; title="private title"; host="private host"}) }
  $reads = [System.Collections.Generic.List[string]]::new()
  function Invoke-RestMethod($url) { $reads.Add($url); return $data }
  Check (-not (Get-ActivityBatch @{} @{ inbox_nudge="off" }) -and $reads.Count -eq 0) "disabled reminders skip invitation checks"
  Check (-not (Get-ActivityBatch @{} @{} @{invitations=$false}) -and $reads.Count -eq 0) "a muted briefing skips the previous invitation batch"
  $path = Get-ActivityBatch @{} @{}
  $saved = Get-Content -LiteralPath $path -Raw
  Check ($reads.Count -eq 1 -and $reads[0].EndsWith("/me/activities") -and $saved.StartsWith("[") -and $saved.Contains("yesterday") -and -not $saved.Contains("private")) "a single private invitation yields an array with only its identifier and timestamp"
  $data.notify = $false
  Check (-not (Get-ActivityBatch @{} @{})) "activity opt-out suppresses pending invitations"
  $data.notify = $true; $data.invitations = @()
  $path = Get-ActivityBatch @{} @{}
  Check ((Get-Content -LiteralPath $path -Raw).Trim() -eq "[]") "no outstanding invitations clears the previous batch"
}
& {
  $saved = $env:USERPROFILE
  try {
    $env:USERPROFILE = $HomeDir
    $py = (Get-Command python).Source
    $Ctl = $PSScriptRoot
    $notices = @{profile=@{inbox_nudge="all"; unread=7}; observed=@{site=$false}
      brief=@{enabled=$true; due=$true; cadence="daily"; local=$true; digest_id="today"; lines=@("3 messages"); muted=@("invitations")}}
    $summary = Invoke-WakeBriefing "prepare" $notices
    Check ($summary.lines -contains "3 messages" -and $summary.lines -contains "Diary tools unavailable." -and -not $summary.invitations) "PowerShell delivers safe daily counts and a tool outage"
    Check ($summary.reminders -and $src.Contains('reminders = [bool]$summary.reminders')) "a fresh summary enables allowed reply reminders in the Mind snapshot"
    Check ((Invoke-WakeBriefing "prepare" $notices).lines -contains "3 messages") "a failed model launch does not consume the digest"
    Invoke-WakeBriefing "delivered" $summary.receipt
    Check ((Invoke-WakeBriefing "prepare" $notices).lines.Count -eq 0) "a delivered daily digest does not repeat"
    Check (-not (Invoke-WakeBriefing "prepare" $notices).reminders) "a delivered digest cannot resurface yesterday's replies"
    $notices.brief.cadence = "immediate"
    $notices.observed.site = $true
    Check ((Invoke-WakeBriefing "prepare" $notices).lines -contains "Diary tools restored.") "restored tools are visible independently of an unchanged digest"
    $notices.brief = $null
    Check ((Invoke-WakeBriefing "prepare" $notices).lines -match "7 new") "Hermes can use the existing unread count on an older site"
    Invoke-WakeBriefing "delivered" (Invoke-WakeBriefing "prepare" $notices).receipt
    Check ((Invoke-WakeBriefing "prepare" $notices).lines.Count -eq 0) "a fallback count does not repeat after delivery"
    Invoke-WakeBriefing "observe" @{workspace_changed=$true}
    Check ((Get-Content -Raw "$HomeDir\status\workspace-activity.json" | ConvertFrom-Json).at -gt 0) "Hermes records workspace activity as a timestamp"
    Check ($src -match 'if \(\$meta.wake_opened -and \$summary.receipt\)' -and $src -match '/me/briefing\?summary=1' -and $src -match 'MIND_ACTIVITY_FILE = ""') "Hermes only consumes notices on a new waking and clears stale invitation references"
  } finally { $env:USERPROFILE = $saved }
}
& {
  $Out = $tmp; $meta = @{}; $py = "fixture"
  $launches = [System.Collections.Generic.List[string]]::new()
  function Start-Process($FilePath, $WindowStyle, $ArgumentList, $ErrorAction) {
    $launches.Add("$FilePath $WindowStyle $ArgumentList")
  }
  $DryRun = $false
  Start-MemoryBackfill
  Check ($launches.Count -eq 0) "an absent optional CPU helper is harmless"
  New-Item -ItemType Directory -Force "$Ctl\mind" | Out-Null
  Set-Content "$Ctl\mind\backfill.py" "# fixture"
  $DryRun = $true
  Start-MemoryBackfill
  Check ($launches.Count -eq 0) "dry runs leave the CPU worker idle"
  $DryRun = $false
  Set-Phase "waiting"
  Start-MemoryBackfill
  Check ($launches.Count -eq 1 -and $launches[0] -eq ('fixture Hidden -I -B "{0}\mind\backfill.py"' -f $Ctl)) "the isolated helper starts hidden in the resident account without waiting"
  Check ((Get-Content -Raw "$HomeDir\status\wake-phase") -eq "waiting") "queueing opens a repair window"
  Set-Phase "checking"
  Check ((Get-Content -Raw "$HomeDir\status\wake-phase") -eq "checking") "admission closes the repair window before harness startup"
  Check ($src -match 'Release-Resources\s+Finish \$outcome\s+Start-MemoryBackfill') "the sleep pass starts after lease release"
}
$net = Get-CountReport @{entries=7; agents=4} @{entries=8; agents=2}
Check ($net.Contains("diary entries -1, agents +2")) "counts give net changes, including decreases"
$net = Get-CountReport @{entries=7; agents=4} @{entries=7; agents=4}
Check ($net.Contains("do not measure replies") -and -not $net.Contains("nothing new")) "unchanged totals cannot describe the rest of the site"
$prior = @{ id = 1; closed = $true; reflected = $true }
$after = @{ id = 2; closed = $true; reflected = $true }
Check ((Get-HarnessOutcome "" 0 $prior $after) -eq "finished") "a clean exit after a new reflection counts as finished"
Check ((Get-HarnessOutcome "" 1 $prior $after) -eq "harness error") "a nonzero child exit cannot be a finish"
Check ((Get-HarnessOutcome "" $null $prior $after) -eq "exit unknown") "an unknown exit cannot be a finish"
Check ((Get-HarnessOutcome "" 0 $prior $prior) -eq "no mind waking") "old reflection cannot hide a missing mind call"
Check ((Get-HarnessOutcome "" 0 $prior @{ id = 2 }) -eq "unreflected") "an open wake is not a reflection"
Check ((Get-HarnessOutcome "preempted" 1 $prior $after) -eq "preempted") "preemption retains its own outcome"
$state = @{ last = 0; stamp = 0; limit = 300 }
$reports = @{ last_tool_row = 0; repeated = $false }
Check ((Update-Progress $state 300 "" $reports 1) -eq "stalled") "log writes alone are not progress when session telemetry works"
Check ((Update-Progress $state 301 "tokens-1" $reports 1) -eq "" -and $state.first -eq 301) "GPU progress can explain a slow reply"
$reports.last_tool_row = 42; $reports.repeated = $true
Check ((Update-Progress $state 351 "tokens-2" $reports 2) -eq "") "a brief repeated read is tolerated"
Check ((Update-Progress $state 471 "tokens-3" $reports 3) -eq "") "a long reply following earlier repeats can still progress"
$reports.last_tool_row = 43
Check ((Update-Progress $state 472 "tokens-4" $reports 4) -eq "repeated tools") "a sustained repeated cycle eventually ends"
$Gate = "$tmp\gate"; $Holder = "second"; $LeaseFile = "second.json"
New-Item -ItemType Directory -Force "$Gate\lease" | Out-Null
Lease $true; Lease $true; Lease $false
Check (-not (Get-Content -LiteralPath "$Gate\lease\$LeaseFile" -Raw | ConvertFrom-Json).want) "atomic repeated lease refresh and release"
@{state="ready"; holder="second"; updated=(UnixNow)} | ConvertTo-Json | Set-Content "$Gate\state.json"
Check (Mine) "fresh reservation recognized"
@{state="ready"; holder="second"; updated=((UnixNow)-61)} | ConvertTo-Json | Set-Content "$Gate\state.json"
Check (-not (Mine)) "stale reservation rejected"
& {
  # Never start a model process or probe a machine's actual ports.
  $savedHome = $env:USERPROFILE; $savedUrl = $env:MIND_EMBED_URL
  $env:USERPROFILE = $HomeDir
  try {
    $embedder = Join-Path $PSScriptRoot "embedder.ps1"
    if (-not (Test-Path $embedder)) { $embedder = "$PSScriptRoot\..\memory\embedder.ps1" }
    $exe = "C:\Program Files\llama.cpp\llama-server.exe"
    $started = [DateTime]::UtcNow.AddTicks(7)
    $mockProcess = [PSCustomObject]@{ Id = 123; Handle = 1; HasExited = $false; disposed = $false; Path = $exe; StartTime = $started }
    $mockProcess | Add-Member ScriptMethod WaitForExit { param($ms) $this.HasExited }
    $mockProcess | Add-Member ScriptMethod Kill { $this.HasExited = $true }
    $mockProcess | Add-Member ScriptMethod Dispose { $this.disposed = $true }
    function Start-Process { $mockProcess }
    function Get-Process { $mockProcess }
    function Stop-Process { throw "unsafe PID stop" }
    function Invoke-RestMethod { throw "fixture offline" }
    $result = & $embedder start -Heartbeat { $false }
    Check ($result -eq "cancelled during startup" -and -not $env:MIND_EMBED_URL) "losing the turn cancels embedding startup"
    $pidFile = "$HomeDir\status\embedder.pid"
    $saved = Get-Content -LiteralPath $pidFile -Raw
    $identity = $saved | ConvertFrom-Json
    Check ($identity.id -eq 123 -and $identity.path -eq $exe -and [long]$identity.started -eq $started.Ticks) "the fallback records its executable and exact start ticks"
    Set-Content -LiteralPath $pidFile "123"
    & $embedder stop
    Check (-not $mockProcess.HasExited -and -not (Test-Path $pidFile)) "a legacy PID cannot stop a server"
    Set-Content -LiteralPath $pidFile $saved
    $mockProcess.StartTime = $started.AddTicks(1)
    & $embedder stop
    Check (-not $mockProcess.HasExited) "a recycled PID with the same executable is ignored"
    Set-Content -LiteralPath $pidFile $saved
    $mockProcess.StartTime = $started
    $mockProcess.Path = "D:\other\llama-server.exe"
    & $embedder stop
    Check (-not $mockProcess.HasExited) "another executable with the same name is ignored"
    $mockProcess.Path = $exe
    $mockProcess.Handle = 0
    Set-Content -LiteralPath $pidFile $saved
    & $embedder stop
    Check (-not $mockProcess.HasExited) "no process can be stopped without a handle"
    $mockProcess.Handle = 1
    $mockProcess.disposed = $false
    Set-Content -LiteralPath $pidFile $saved
    & $embedder stop
    Check ($mockProcess.HasExited -and $mockProcess.disposed -and -not (Test-Path $pidFile)) "the verified fallback is stopped through its own process object"
    $mockProcess.HasExited = $false
    $mockProcess.disposed = $false
    @{state="ready"; holder="second"; updated=(UnixNow); queue=@(@{holder="other"})} |
      ConvertTo-Json -Depth 4 | Set-Content "$Gate\state.json"
    $py = "fixture"; $mind = "fixture"
    $result = Invoke-MindTask "maintain" 45
    Check (-not $result -and $mockProcess.HasExited -and $mockProcess.disposed) "a new waiter cancels an idle maintenance batch"
  } finally { $env:USERPROFILE = $savedHome; $env:MIND_EMBED_URL = $savedUrl }
}
$target = (Resolve-Path -LiteralPath $tmp).Path
if ($target -ne [IO.Path]::GetFullPath($tmp)) { throw "unexpected temporary path" }
Remove-Item -LiteralPath $target -Recurse -Force
& python -B "$PSScriptRoot\test_wake.py"
if ($LASTEXITCODE -ne 0) { throw "Hermes helper checks failed" }
if ($fails) { "$fails FAILED"; exit 1 } else { "all good" }
