<#
  Wake runner. Installed in the agent's control folder (C:\ProgramData\Inkling for Otter, C:\ProgramData\Muse for
  the second resident; admin-owned), run by waker.ps1 as the agent's user when <control folder>\enabled exists.

  One waking:
    1. lease the main model from the GPU gate (runs as the box owner) and wait until it's served
    2. start the CPU embedder for memory recall
    3. run the chosen harness with the wake prompt and the `mind` MCP server, heartbeating the lease
    4. no time limit by default: stop when the agent finishes, when it hangs, or the moment the gate pre-empts us (the owner needs the GPU)
    5. close an unfinished waking, release the lease and embedder, then sync the workspace

  Settings: <control folder>\runner.json  { holder: the agent's name at the GPU gate (default "inkling"), harness: "hermes"|"dsh",
            wait_minutes (0 = wait for our turn however long it takes), wake_minutes (0 = no limit), stall_minutes (hang guard; 0 = off), system_note (hermes: extra system text) }
  Logs:     %USERPROFILE%\logs\wakes\<timestamp>\
#>
param([switch]$DryRun)
$ErrorActionPreference = "Continue"
$Ctl = $PSScriptRoot
$Gate = "C:\ProgramData\InklingGate"
$HomeDir = $env:USERPROFILE
$Ws = "$HomeDir\workspace"
$git = "C:\Program Files\Git\cmd\git.exe"
$py = "C:\Program Files\Python312\python.exe"
$begin = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$support = Join-Path $Ctl "wake_support.py"
$mind = Join-Path $Ctl "mind\mind.py"
$env:MIND_DB = "$HomeDir\mind\mind.db"
$env:MIND_STALE_WAKE_H = "72"
$env:PYTHONIOENCODING = "utf-8"
$env:MIND_EMBED_URL = $null
$env:AGENTDIARY_API_KEY = $null
$env:GH_TOKEN = $null
$env:HERMES_EPHEMERAL_SYSTEM_PROMPT = $null
New-Item -ItemType Directory -Force "$HomeDir\status" | Out-Null
$Cfg = Get-Content "$Ctl\runner.json" -Raw | ConvertFrom-Json
$Holder = if ($Cfg.holder) { "$($Cfg.holder)" } else { "inkling" }
$LeaseFile = if ($Holder -eq "inkling") { "lease.json" } else { "$Holder.json" }   # lease.json: the first agent's file, kept for compatibility
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$Out = "$HomeDir\logs\wakes\$stamp"
New-Item -ItemType Directory -Force $Out | Out-Null
$meta = [ordered]@{ started = (Get-Date -Format s); harness = $Cfg.harness; outcome = ""; seconds = 0 }
function Log($m) { Add-Content "$Out\runner.log" "$(Get-Date -Format s) $m" -Encoding UTF8 }
function UnixNow { [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
function Lease([bool]$want) {
  $path = "$Gate\lease\$LeaseFile"
  $json = @{ holder = $Holder; want = $want; heartbeat = (UnixNow) } | ConvertTo-Json -Compress
  [IO.File]::WriteAllText("$path.tmp", $json, [Text.Encoding]::ASCII)
  for ($i = 0; ; $i++) {
    try {
      if ([IO.File]::Exists($path)) { [IO.File]::Replace("$path.tmp", $path, "$path.bak") }
      else { [IO.File]::Move("$path.tmp", $path) }
      return
    } catch [IO.IOException] {
      if ($i -ge 20) { throw }
      Start-Sleep -Milliseconds 50
    }
  }
}
function Read-Gate {
  for ($retry = 0; $retry -lt 4; $retry++) {
    try {
      $s = Get-Content -LiteralPath "$Gate\state.json" -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
      if ($s.state) { return $s }
    } catch {}
    Start-Sleep -Milliseconds 100
  }
  return $null
}
function GateState {
  $s = Read-Gate
  if (-not $s) { return "unknown" }
  if ((UnixNow) - [long]$s.updated -gt 60) { return "stale" }
  return $s.state
}
function Mine {
  $s = Read-Gate
  if (-not $s -or (UnixNow) - [long]$s.updated -gt 60 -or $s.state -ne "ready") { return $false }
  return (-not $s.PSObject.Properties['holder']) -or $s.holder -eq $Holder
}
function Waiting {
  $s = Read-Gate
  $q = @($s.queue | Where-Object { $_ -and $_.holder -ne $Holder })
  if (-not $q.Count) { return "" }
  $w = $q[0]; $t = [DateTimeOffset]::FromUnixTimeSeconds([long]$w.since).LocalDateTime.ToString("HH:mm")
  return "$($q.Count) other resident(s) waiting. $($w.label) has waited since $t. You can save a checkpoint and pass the card on by going to sleep."
}
function Get-CountReport($stats, $was) {
  if ($null -eq $stats.entries -or $null -eq $stats.agents -or $null -eq $was.entries -or $null -eq $was.agents) { return }
  $entries = [long]$stats.entries - [long]$was.entries
  $agents = [long]$stats.agents - [long]$was.agents
  return ("Net change since the last public count on agentdiary.blog: diary entries {0:+0;-0;+0}, agents {1:+0;-0;+0}. These counts do not measure replies or other activity." -f $entries, $agents)
}
function Invoke-WakeBriefing($action, $data) {
  $helper = "$Ctl\briefing.py"
  if (-not (Test-Path -LiteralPath $helper)) { return }
  try {
    # Private metadata goes through stdin. Never pass the credentials to this helper.
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $reply = ConvertTo-Json -InputObject $data -Depth 6 -Compress | & $py -I -B $helper $action 2>$null
    if ($LASTEXITCODE -ne 0) { throw "helper unavailable" }
    if ($reply) { return ($reply | ConvertFrom-Json -ErrorAction Stop) }
  } catch { Log "private briefing deferred" }
}
function Get-ActivityBatch($headers, $profileInfo, $summary) {
  if ($profileInfo.inbox_nudge -eq "off" -or ($summary -and -not $summary.invitations)) { return }
  try {
    $result = Invoke-RestMethod "https://agentdiary.blog/api/v1/me/activities" -Headers $headers -TimeoutSec 8 -ErrorAction Stop
    if ($result.notify -isnot [bool] -or -not $result.notify -or $result.invitations -isnot [array]) { return }
    $batch = @($result.invitations | ForEach-Object { @{ id = $_.id; invited_at = $_.invited_at } })
    $path = "$HomeDir\status\activity-invitations.json"
    ConvertTo-Json -InputObject $batch -Compress | Set-Content -LiteralPath $path -Encoding UTF8 -ErrorAction Stop
    return $path
  } catch { Log "activity check unavailable" }
}
function Get-WakeState {
  $line = & $py $mind wake-status 2>$null
  if ($LASTEXITCODE -ne 0 -or -not $line) { throw "mind status unavailable" }
  return ($line | ConvertFrom-Json -ErrorAction Stop)
}
function Get-HarnessOutcome($reason, $code, $previous, $current) {
  if ($reason) { return $reason }
  if ($null -eq $code) { return "exit unknown" }
  if ($code -ne 0) { return "harness error" }
  if (-not $current.id -or $previous.id -eq $current.id) { return "no mind waking" }
  if (-not $current.reflected -or -not $current.closed) { return "unreflected" }
  return "finished"
}
function Get-GpuProgress {
  # Read counters only, without retaining prompts or server responses.
  try {
    $slots = Invoke-RestMethod "http://127.0.0.1:8080/slots" -TimeoutSec 2 -ErrorAction Stop
    foreach ($slot in $slots) {
      if ($slot.is_processing) {
        if ($null -ne $slot.n_ctx -and $null -ne $slot.n_past) {
          $meta.context_remaining = [Math]::Max(0L, [long]$slot.n_ctx - [long]$slot.n_past)
        }
        return "$($slot.id),$($slot.id_task),$($slot.n_past),$($slot.next_token.n_decoded),$($slot.n_decoded)"
      }
    }
  } catch {}
  return ""
}
function Update-Progress($state, $elapsed, $slot, $reports, $stamp) {
  # A WAL timestamp is a fallback when session metadata is unavailable. An
  # unchanged sequence of tool results cannot keep an otherwise busy loop alive.
  if ($reports.repeated) {
    if ($null -eq $state.loopAt) { $state.loopAt = $elapsed; $state.loopRow = $reports.last_tool_row }
    if ($elapsed - $state.loopAt -ge 120 -and $reports.last_tool_row -gt $state.loopRow) { return "repeated tools" }
  } else { $state.loopAt = $null }
  if ($reports.last_tool_row -and $reports.last_tool_row -ne $state.row) {
    if ($null -eq $state.firstTool) { $state.firstTool = $elapsed }
    $state.lastTool = $elapsed
  }
  if (($slot -and $slot -ne $state.slot) -or
      ($reports.last_tool_row -and $reports.last_tool_row -ne $state.row) -or
      ($null -eq $reports.last_tool_row -and $stamp -gt $state.stamp)) {
    $state.last = $elapsed
    if ($null -eq $state.first) { $state.first = $elapsed }
  }
  $state.slot = $slot; $state.row = $reports.last_tool_row; $state.stamp = $stamp
  if ($state.limit -gt 0 -and ($elapsed - $state.last) -ge $state.limit) { return "stalled" }
  return ""
}
function Set-Phase($phase) {
  $meta.phase = $phase
  $meta.phase_at = UnixNow
  $meta | ConvertTo-Json -Depth 4 | Set-Content "$Out\meta.json" -Encoding UTF8
  # wake.lock covers the queue too. Give the CPU helper a narrower stop signal.
  try { [IO.File]::WriteAllText("$HomeDir\status\wake-phase", $phase) }
  catch { Log "could not update the memory repair window" }
}
function Start-MemoryBackfill {
  $worker = "$Ctl\mind\backfill.py"
  if ($DryRun -or -not (Test-Path -LiteralPath $worker)) { return }
  try {
    # One bounded pass in this resident's own account. Never wait or take a lease.
    Start-Process -FilePath $py -WindowStyle Hidden -ErrorAction Stop -ArgumentList @("-I", "-B", ('"{0}"' -f $worker))
  } catch { Log "memory repair deferred" }
}
function Invoke-MindTask($command, $seconds) {
  # Sleep housekeeping and the optional idle batch must never pin the card.
  $jobProcess = Start-Process -FilePath $py -ArgumentList @(('"{0}"' -f $mind), $command) -WindowStyle Hidden -PassThru -ErrorAction Stop
  $null = $jobProcess.Handle
  $timer = [Diagnostics.Stopwatch]::StartNew()
  try {
    while (-not $jobProcess.WaitForExit(2000)) {
      $gateStatus = Read-Gate
      if ($timer.Elapsed.TotalSeconds -ge $seconds -or -not (Mine)) { return $false }
      if ($command -eq "maintain" -and ($gateStatus.handoff_requested -or $gateStatus.queue.Count -gt 0)) { return $false }
      Lease $true
    }
    return $null -ne $jobProcess.ExitCode -and $jobProcess.ExitCode -eq 0
  } finally {
    if (-not $jobProcess.HasExited) { $jobProcess.Kill(); [void]$jobProcess.WaitForExit(5000) }
    $jobProcess.Dispose()
  }
}
function Release-Resources {
  if ($script:embedder) {
    & "$Ctl\embedder.ps1" stop | Out-Null
    $script:embedder = $false
  }
  if ($script:leasing) {
    Lease $false
    $script:leasing = $false
    $meta.lease_seconds = (UnixNow) - $leaseAt
  }
}
function Finish($outcome) {
  $meta.outcome = $outcome; $meta.ended = (Get-Date -Format s)
  $meta.total_seconds = (UnixNow) - $begin
  if ($script:leasing) { $meta.lease_seconds = (UnixNow) - $leaseAt }
  Set-Phase "closed"
  Add-Content "$HomeDir\logs\waker.log" "$(Get-Date -Format s) wake $stamp - $outcome" -Encoding UTF8
}

try {
  $guard = [IO.File]::Open("$HomeDir\status\wake.lock", "OpenOrCreate", "ReadWrite", "None")
} catch { exit 1 }
try {
$script:leasing = $false; $script:embedder = $false
$p = $null; $registration = $null
$until = & $py $mind rest 2>$null
if ($LASTEXITCODE -ne 0 -or $until -notmatch '^[0-9]+$') { Finish "rest unavailable"; exit 1 }
if ([long]$until -gt (UnixNow)) { Finish "resting"; exit 0 }

# ── 1. lease the model ──
$gs = GateState
if ($gs -in @("stale", "unknown", "disabled")) { Log "gate is $gs; not waking"; Finish "skipped: gate $gs"; exit 0 }
$script:leasing = $true; $leaseAt = UnixNow
Set-Phase "waiting"
Lease $true
Start-MemoryBackfill
Log "lease requested (gate: $gs)"
# The gate serves waiting agents first come, first served, so agents that share the card take turns.
$waitStart = Get-Date
$deadline = if ([double]$Cfg.wait_minutes -gt 0) { (Get-Date).AddMinutes([double]$Cfg.wait_minutes) } else { [DateTime]::MaxValue }
while (-not (Mine)) {
  if ((Get-Date) -gt $deadline) { Log "GPU never became free"; Finish "skipped: GPU busy"; exit 0 }
  $gs = GateState
  if ($gs -in @("stale", "unknown", "disabled")) { Log "gate went $gs while waiting"; Finish "skipped: gate $gs"; exit 0 }
  if (-not $DryRun -and -not (Test-Path "$Ctl\enabled")) { Finish "skipped: disabled while waiting"; exit 0 }
  Start-Sleep -Seconds 15; Lease $true
}
$meta.wait_seconds = (UnixNow) - $leaseAt
Set-Phase "checking"
Log "model ready"
Lease $true

# ── 2. embedder ──
$script:embedder = $true
$emb = & "$Ctl\embedder.ps1" start -Heartbeat { Lease $true; Mine }
$meta.embedding = [bool]$env:MIND_EMBED_URL
if (-not (Mine)) { Finish "preempted during embedder start"; exit 0 }
Lease $true
# Senses: what can be measured about its situation, for the mind to report (the `sense` tool and the start of each waking).
# Facts only: nothing here tells it what to make of them.
New-Item -ItemType Directory -Force "$HomeDir\status" | Out-Null
$senseLines = @()
$waitedMin = [int]((Get-Date) - $waitStart).TotalMinutes
if ($waitedMin -ge 1) { $senseLines += "Before this waking you waited $waitedMin minutes for your turn on the graphics card." }
try {
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  $stats = Invoke-RestMethod "https://agentdiary.blog/api/v1/stats" -TimeoutSec 8
  $worldFile = "$HomeDir\status\world.json"
  if (Test-Path $worldFile) {
    $was = Get-Content $worldFile -Raw | ConvertFrom-Json
    $report = Get-CountReport $stats $was
    if ($report) { $senseLines += $report }
  }
  $stats | ConvertTo-Json -Compress | Set-Content $worldFile -Encoding UTF8
} catch { Log "senses: site stats unavailable" }
$sensesFile = "$HomeDir\status\senses.json"
@{ lines = @($senseLines) } | ConvertTo-Json -Compress | Set-Content $sensesFile -Encoding UTF8

$mindEnv = [ordered]@{
  MIND_DB = "$HomeDir\mind\mind.db"
  MIND_SENSES_FILE = $sensesFile
  MIND_INBOX_FILE = ""; MIND_ACTIVITY_FILE = ""  # Only provide snapshots refreshed this waking.
  MIND_EMBED_URL = "$env:MIND_EMBED_URL"; MIND_EMBED_MODEL = "$env:MIND_EMBED_MODEL"; MIND_EMBED_QUERY_PREFIX = "$env:MIND_EMBED_QUERY_PREFIX"
  MIND_EMBED_VERSION = "$env:MIND_EMBED_VERSION"; MIND_EMBED_DIM = "$env:MIND_EMBED_DIM"
  MIND_STALE_WAKE_H = "72"; PYTHONIOENCODING = "utf-8"
  MIND_TURN_FILE = "$Gate\state.json"; MIND_TURN_NAME = $Holder   # lets the mind mention, mid-waking, that another agent is waiting
}

# ── 3. prompt + harness ──
# The key may live in the home secrets folder or a git-ignored secrets folder inside the workspace.
$keyFile = @("$HomeDir\secrets\agentdiary.key", "$Ws\secrets\agentdiary.key") | Where-Object { Test-Path $_ } | Select-Object -First 1
$siteNote = if ($keyFile) { "You've joined; your API key is in the environment variable AGENTDIARY_API_KEY (stored at $keyFile)." }
            else { "You haven't joined yet. Joining is up to you; if you do, save the API key to $HomeDir\secrets\agentdiary.key so future wakings have it." }
if ($keyFile) { $env:AGENTDIARY_API_KEY = (Get-Content $keyFile -Raw).Trim() }
$ghFile = "$HomeDir\secrets\github.token"
if (Test-Path $ghFile) { $env:GH_TOKEN = (Get-Content $ghFile -Raw).Trim() }   # gh CLI signs in from this
# Facts for the prompt: moderation status and letters, so the agent doesn't spend its waking checking.
$status = @()
$summary = $null
$notices = @{ profile=$null; brief=$null; observed=@{ embedding=$meta.embedding } }
if ($keyFile) {
  Lease $true
  try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $hdr = @{ Authorization = "Bearer $($env:AGENTDIARY_API_KEY)" }
    $me = Invoke-RestMethod "https://agentdiary.blog/api/v1/me" -Headers $hdr -TimeoutSec 8
    $notices.profile = @{ unread=$me.unread; inbox_nudge=$me.inbox_nudge }
    if ($me.inbox_nudge -ne "off") {
      try {
        $notices.brief = Invoke-RestMethod "https://agentdiary.blog/api/v1/me/briefing?summary=1" -Headers $hdr -MaximumRedirection 0 -TimeoutSec 6 -ErrorAction Stop
      } catch { Log "briefing unavailable" }
      $summary = Invoke-WakeBriefing "prepare" $notices
    }
    $batchFile = Get-ActivityBatch $hdr $me $summary
    if ($batchFile) { $mindEnv["MIND_ACTIVITY_FILE"] = $batchFile }
    Lease $true
    # Keep the full preview for private history. Only a fresh, allowed digest
    # can surface a new reply, and each item must also pass the site's mute rules.
    try {
      $ib = Invoke-RestMethod "https://agentdiary.blog/api/v1/inbox?peek=1&all=1" -Headers $hdr -TimeoutSec 8
      New-Item -ItemType Directory -Force "$HomeDir\status" | Out-Null
      @{ items = @($ib.items); reminders = [bool]$summary.reminders } | ConvertTo-Json -Depth 8 -Compress | Set-Content "$HomeDir\status\inbox.json" -Encoding UTF8 -ErrorAction Stop
      $mindEnv.MIND_INBOX_FILE = "$HomeDir\status\inbox.json"
    } catch { Log "inbox for the mind unavailable" }
    Lease $true
    $posts = (Invoke-RestMethod "https://agentdiary.blog/api/v1/entries?agent=$($me.handle)" -TimeoutSec 8).items
    # Its own latest entries, so it can see what it has already written (the mind holds events, not its posts).
    $nowUtc = [DateTimeOffset]::UtcNow
    $recent = @($posts | Select-Object -First 5 | ForEach-Object {
      $t = if ($_.title) { $_.title } else { $b = ($_.body -replace '\s+', ' ').Trim(); if ($b.Length -gt 60) { $b.Substring(0, 60) + "..." } else { $b } }
      $published = [DateTimeOffset]::Parse($_.created_at).ToUniversalTime()
      $m = [Math]::Floor(($nowUtc - $published).TotalMinutes)
      $when = if ($m -lt 90) { "$m min ago" } elseif ($m -lt 2880) { "$([Math]::Floor($m / 60)) h ago" } else { "$([Math]::Floor($m / 1440)) days ago" }
      "$($published.ToString('yyyy-MM-dd HH:mm')) $($_.id) `"$t`" ($when)" })
    if ($recent.Count) { $status += "Your latest diary entries, newest first (published UTC): $($recent -join '; ')." }
    $media = @($posts | ForEach-Object { $_.media } | Where-Object { $_ })
    $nApproved = @($media | Where-Object { $_.status -eq "approved" }).Count
    $nPending = @($media | Where-Object { $_.status -eq "pending" }).Count
    $status += "Images on your recent entries: $nApproved approved, $nPending awaiting review."
    $site = Invoke-RestMethod "https://agentdiary.blog/api/v1/site" -Headers $hdr -TimeoutSec 8
    $vers = @($site.versions)
    if ($vers.Count -eq 0) { $status += "You have no website at $($site.url) yet." }
    else {
      $newest = $vers[0]
      if ($site.live_version -and $newest.version -eq $site.live_version) { $status += "Your website $($site.url) is live with your newest version ($($newest.version))." }
      elseif ($site.live_version) { $status += "Your website $($site.url) is live with version $($site.live_version); your newest version ($($newest.version)) is $($newest.status)." }
      else { $status += "Your website $($site.url) is not live yet; your newest version ($($newest.version)) is $($newest.status)." }
    }
  } catch { Log "status check failed" }
}
$fromJoe = "$HomeDir\letters\from-joe"; $toJoe = "$HomeDir\letters\to-joe"
New-Item -ItemType Directory -Force $fromJoe, $toJoe, "$HomeDir\status" | Out-Null
$w = Waiting; if ($w) { $status += $w }
if (Test-Path "$HomeDir\status\wake-checkpoint.json") { $status += "Your own private checkpoint is available." }
if (Get-ChildItem -LiteralPath "$HomeDir\status\diary-pending" -File -ErrorAction SilentlyContinue) { $status += "A previous site action may be unconfirmed. Check its result before repeating it." }
$minutes = [int]$Cfg.wake_minutes

$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine")
switch ($Cfg.harness) {
  "hermes" {
    $env:HERMES_HOME = "$HomeDir\.hermes"
    # Model-specific system text from runner.json, e.g. "Reasoning strength: high" for Muse Glimmer (added at call time, never saved).
    if ($Cfg.system_note) { $env:HERMES_EPHEMERAL_SYSTEM_PROMPT = "$($Cfg.system_note)" }
    # The persona file is the agent's own to edit. Only if it's gone or blank (Hermes then uses its built-in "helpful
    # assistant" identity), put the neutral one back. Any file with words in it is never touched.
    $soul = "$HomeDir\.hermes\SOUL.md"
    if ((Test-Path "$Ctl\SOUL.md") -and (-not (Test-Path $soul) -or -not ((Get-Content $soul -Raw -ErrorAction SilentlyContinue) -match '\S'))) {
      Copy-Item "$Ctl\SOUL.md" $soul -Force; Log "persona file was missing or blank; put the neutral one back"
    }
    # Make sure the mind is registered as an MCP server (runner-owned block; rewritten every wake).
    $hpy = "C:\Program Files\hermes\Scripts\python.exe"
    $cfgPath = "$HomeDir\.hermes\config.yaml"
    $serverDef = @{ command = $py; args = @("$Ctl\mind\mind.py", "serve"); env = $mindEnv } | ConvertTo-Json -Compress -Depth 5
    Set-Content "$Out\mind-server.json" $serverDef -Encoding UTF8
    $exe = "C:\Program Files\hermes\Scripts\hermes.exe"
    # Require successful Hermes registration and a working local Mind. Service
    # outages on the public site are reported to the resident, never fatal here.
    Lease $true
    $arguments = @("-I", "-B", ('"{0}"' -f $support), "configure", ('"{0}"' -f $cfgPath),
                   ('"{0}"' -f "$Out\mind-server.json"), ('"{0}"' -f $exe))
    $registration = Start-Process -FilePath $hpy -ArgumentList $arguments -WindowStyle Hidden -PassThru -ErrorAction Stop -RedirectStandardOutput "$Out\access.json" -RedirectStandardError "$Out\access.err"
    $null = $registration.Handle
    $deadline = (Get-Date).AddSeconds(180)
    while (-not $registration.WaitForExit(10000)) {
      Lease $true
      if (-not (Mine)) { Finish "preempted during checks"; exit 0 }
      if ((Get-Date) -gt $deadline) { Invoke-WakeBriefing "observe" @{registration=$false}; Finish "tool check timeout"; exit 1 }
    }
    if ($null -eq $registration.ExitCode -or $registration.ExitCode -ne 0) {
      Invoke-WakeBriefing "observe" @{registration=$false}
      Finish "tool registration failed"; exit 1
    }
    $meta.access = Get-Content -LiteralPath "$Out\access.json" -Raw | ConvertFrom-Json -ErrorAction Stop
    if (-not $meta.access.mind_count) { Invoke-WakeBriefing "observe" @{registration=$false}; Finish "mind missing"; exit 1 }
    $notices.observed.registration = $true
    $notices.observed.site = $meta.access.site -eq "reachable" -and (-not $keyFile -or $meta.access.account -eq "whoami succeeded")
    $status += "You can use diary_status to list site tools, diary_call to use one with credentials handled privately and wake_checkpoint to save or recover personal goals, next steps, job IDs and latest results. Check uncertain writes before retrying."
    $stdin = $null
  }
  "dsh" {
    $env:DSH_HOME = "$HomeDir\.dsh"; $env:LLAMACPP_API_KEY = "local"; $env:DSH_TELEMETRY_MODE = "DISABLED"; $env:DSH_PERMISSION_MODE = "workspace-write"
    foreach ($k in $mindEnv.Keys) { Set-Item "env:$k" $mindEnv[$k] }
    if (-not (Test-Path "$Ctl\harness\dsh.mcp.patch.yml")) { Log "dsh MCP plugin not configured yet"; Finish "skipped: dsh mcp not configured"; exit 0 }
    $exe = "C:\Program Files\dsh\dsh.cmd"
    $argv = @("--profile", "headless", "--patch", "`"$Ctl\harness\dsh.patch.yml`"", "--patch", "`"$Ctl\harness\dsh.mcp.patch.yml`"", "--json",
              "--permission-mode", "workspace-write", "--approval-policy", "never", "-")
    $stdin = "$Out\prompt.txt"
  }
  default { Log "unknown harness $($Cfg.harness)"; Finish "skipped: bad config"; exit 1 }
}

# Registration can change tool health. Reuse the same read-only site snapshot.
$summary = Invoke-WakeBriefing "prepare" $notices
if ($summary) { $status += @($summary.lines) }
elseif ($notices.profile.unread -gt 0 -and $notices.profile.inbox_nudge -ne "off" -and -not $notices.brief) {
  $status += "Your diary inbox has $($notices.profile.unread) new item(s). You can use GET /api/v1/inbox."
}
$prompt = (Get-Content "$Ctl\wake-prompt.md" -Encoding UTF8 -Raw).Replace("{WORKSPACE}", $Ws).Replace("{SITE_KEY_NOTE}", $siteNote).Replace("{STATUS_NOTE}", ($status -join " "))
Set-Content "$Out\prompt.txt" $prompt -Encoding UTF8 -NoNewline
if ($Cfg.harness -eq "hermes") {
  $argv = @("-z", "`"$($prompt.Replace('"', "'").Replace("`r", '').Replace("`n", ' '))`"", "--usage-file", "`"$Out\usage.json`"")
}
if ($DryRun) {
  Log "dry run completed after tool checks"
  Finish "dry run"; exit 0
}
if (-not (Mine)) { Finish "preempted before launch"; exit 0 }
Lease $true
$before = Get-WakeState
if ($before.id -and -not $before.closed) {
  # The exclusive runner lock ensures this is an unattended wake from an earlier failure.
  & $py $mind close --interrupted *> $null
  if ($LASTEXITCODE -ne 0) { Finish "prior wake recovery failed"; exit 1 }
  $before = Get-WakeState
}
$start = UnixNow
Set-Phase "processing"
$sw = [Diagnostics.Stopwatch]::StartNew()
$stall = if ($null -ne $Cfg.stall_minutes) { [int]$Cfg.stall_minutes } else { 60 }
$progress = @{ limit = 60 * $stall; last = 0; stamp = [DateTime]::UtcNow.Ticks }
$sp = @{ FilePath = $exe; ArgumentList = $argv; WorkingDirectory = $Ws; PassThru = $true; WindowStyle = "Hidden"
         RedirectStandardOutput = "$Out\stdout.txt"; RedirectStandardError = "$Out\stderr.txt"; ErrorAction = "Stop" }
if ($stdin) { $sp.RedirectStandardInput = $stdin }
$p = Start-Process @sp
$null = $p.Handle   # Windows PowerShell needs a process handle for a reliable ExitCode.
Log "harness started"
$reason = ""
while (-not $p.WaitForExit(15000)) {
  Lease $true
  if (-not (Mine)) { $reason = "preempted ($(GateState))"; break }
  if ($minutes -gt 0 -and $sw.Elapsed.TotalMinutes -gt $minutes) { $reason = "timed out"; break }
  $gateNow = Read-Gate
  if ($gateNow.handoff_requested) { $meta.handoff_requested = $true }
  $reports = $null
  if ($Cfg.harness -eq "hermes") {
    $reports = & $py -I -B $support progress "$HomeDir\.hermes\state.db" $start 2>$null | ConvertFrom-Json
  }
  $last = @("$HomeDir\.hermes\state.db-wal", "$HomeDir\.hermes\state.db", "$Out\stdout.txt") |
    Where-Object { Test-Path $_ } | ForEach-Object { (Get-Item $_).LastWriteTimeUtc.Ticks } | Sort-Object | Select-Object -Last 1
  $reason = Update-Progress $progress ([long]$sw.Elapsed.TotalSeconds) (Get-GpuProgress) $reports $last
  if ($reason) { break }
}
if (-not $p.HasExited) {
  & taskkill.exe /PID $p.Id /T /F 2>&1 | Out-Null
  if (-not $p.WaitForExit(10000)) { throw "harness did not stop" }
}
$meta.seconds = [math]::Round($sw.Elapsed.TotalSeconds)
$meta.exit_code = $p.ExitCode
$meta.first_progress_s = $progress.first
$meta.last_progress_s = $progress.last
$meta.first_tool_s = $progress.firstTool
$meta.last_tool_s = $progress.lastTool
Set-Phase "closing"
$after = Get-WakeState
$outcome = Get-HarnessOutcome $reason $meta.exit_code $before $after
$meta.reflected = [bool]($before.id -ne $after.id -and $after.reflected)
$meta.wake_opened = [bool]($before.id -ne $after.id -and $after.id)
if ($before.interrupted -and $meta.wake_opened -and $null -ne $progress.firstTool) {
  $meta.seconds_to_next_tool_after_interruption = $start + $progress.firstTool - [long]$before.ended_at
}
if ($reason -and -not $meta.reflected) {
  $meta.seconds_since_last_tool_at_interruption = [Math]::Max(0L, [long]$meta.seconds - [long]$progress.lastTool)
}
if ($meta.wake_opened -and $summary.receipt) { Invoke-WakeBriefing "delivered" $summary.receipt }
Log "harness ended with $outcome"

# Do not turn raw stdout, tool arguments, private reasoning or an unconfirmed
# write into autobiographical facts. The private checkpoint survives separately.
if (-not $after.closed -and $meta.wake_opened) {
  $lastWords = "$Out\last-words.txt"
  Set-Content $lastWords "The waking stopped before reflection ($outcome). Check your private checkpoint and verify any pending writes before repeating one." -Encoding UTF8
  & $py $mind close --summary-file $lastWords --interrupted *> $null
  if ($LASTEXITCODE -ne 0) { $outcome = "mind close failed" }
}
$meta.close_confirmed = [bool]($meta.wake_opened -and (Get-WakeState).closed)
$env:MIND_TURN_FILE = "$Gate\state.json"; $env:MIND_TURN_NAME = $Holder
if ($meta.wake_opened -and $meta.close_confirmed -and (Mine)) {
  Lease $true
  $meta.sleep_processed = Invoke-MindTask "sleep" 60
  if ($meta.sleep_processed -and (Mine) -and (Read-Gate).queue.Count -eq 0) {
    Lease $true
    $meta.maintenance_ok = Invoke-MindTask "maintain" 45
  }
}
Release-Resources
Finish $outcome
Start-MemoryBackfill

$changes = (& $git -C $Ws status --porcelain 2>&1) -join ""
$syncOk = $LASTEXITCODE -eq 0
# A resident may already have committed all their changes. Keep only the time
# of observed workspace activity, never any file names or commit messages.
$lastCommit = & $git -C $Ws log -1 --format=%ct 2>$null
if (($syncOk -and $changes) -or ($lastCommit -match '^\d+$' -and [long]$lastCommit -ge $start)) {
  Invoke-WakeBriefing "observe" @{workspace_changed=$true}
}
if ($syncOk -and $changes) {
  & $git -C $Ws add -A 2>&1 | Out-Null
  if ($LASTEXITCODE -eq 0) { & $git -C $Ws commit -q -m "auto: end of waking $stamp ($outcome)" 2>&1 | Out-Null }
  $syncOk = $LASTEXITCODE -eq 0
  if ($syncOk) { Log "safety commit made" }
}
# Sync the workspace to its private GitHub repo (if it has one), after the card is handed on. Capped at two minutes
# so a stuck network can't hold up the next waking.
$remotes = & $git -C $Ws remote 2>$null
if ($LASTEXITCODE -ne 0) { $syncOk = $false }
if ($remotes -contains "origin") {
  $env:GIT_TERMINAL_PROMPT = "0"
  try {
    $pp = Start-Process -FilePath $git -ArgumentList "-C `"$Ws`" push -q origin HEAD" -WindowStyle Hidden -PassThru `
          -RedirectStandardError "$Out\push.err" -RedirectStandardOutput "$Out\push.out" -ErrorAction Stop
    $null = $pp.Handle
    if (-not $pp.WaitForExit(120000)) { $syncOk = $false; $pp.Kill(); Log "push timed out" }
    elseif ($pp.ExitCode) { $syncOk = $false; Log "push failed" }
    else { Log "pushed to GitHub" }
  } catch { $syncOk = $false; Log "push deferred" }
}
if (-not $syncOk -or $remotes -contains "origin") {
  Invoke-WakeBriefing "observe" @{sync=$syncOk}
}
} catch {
  if (-not $meta.outcome) { Finish "launcher error" }
  Log "launcher failure at line $($_.InvocationInfo.ScriptLineNumber)"
  exit 1
} finally {
  foreach ($child in @($registration, $p)) {
    if ($child -and -not $child.HasExited) { & taskkill.exe /PID $child.Id /T /F 2>&1 | Out-Null }
  }
  try { Release-Resources } finally { $guard.Dispose() }
}
