<#
  GPU gate: serves one agent's model at a time, only when the GPU is free, and pre-empts it the moment it isn't.
  Runs as the box owner, never as an agent. Agents can't read the model files, so this is the only way a
  model gets onto the GPU.

  A live holder can finish its work. A long wait triggers a voluntary handoff request for the next safe
  checkpoint. On release the next eligible resident is the one that has been waiting longest.

  Protocol (files in C:\ProgramData\InklingGate):
    gate.json            config (admin-owned). "models" maps a holder name to its model settings; the
                         top-level model settings are used for any holder without an entry.
    state.json           written here, readable by everyone:
                         { state: idle|busy|waiting|loading|ready|preempted|disabled, reason, since, updated, url,
                           holder: <who the model is loaded for, or "">, turn_since, longest_wait_s, handoff_requested,
                           queue: [ { holder, label, since } ]   others waiting, longest first }
    lease\<name>.json    written by an agent's runner: { holder, want: true|false, heartbeat: <unix seconds> }
                         A lease is live while want=true and the heartbeat is < lease_timeout_s old.
                         (lease.json is the first agent's file, kept for compatibility.)
    disabled             if this file exists, nothing is served

  Test mode: -DryRun pretends to serve (no llama-server); -BusyName overrides the "busy" process name.
#>
param([switch]$DryRun, [string]$BusyName = "", [double]$IdleMinutes = -1, [int]$OtherGpuLimitMB = -1, [int]$MaxLoops = 0, [string]$Root = "C:\ProgramData\InklingGate")
$ErrorActionPreference = "Continue"
$Cfg = Get-Content "$Root\gate.json" -Raw | ConvertFrom-Json
$cfgTime = (Get-Item "$Root\gate.json").LastWriteTimeUtc   # a changed gate.json is read again (its "models" at once; port and the busy rules need a restart)
$busyNames = if ($BusyName) { @($BusyName) } else { @($Cfg.busy_process_names) }
$idleNeeded = if ($IdleMinutes -ge 0) { $IdleMinutes } else { [double]$Cfg.idle_minutes }
$otherLimit = if ($OtherGpuLimitMB -ge 0) { $OtherGpuLimitMB } else { [int]$Cfg.other_gpu_mb }
$ignore = @($Cfg.ignore_gpu_processes)
$port = [int]$Cfg.port
$url = "http://127.0.0.1:$port/v1"
$log = "$Root\gate.log"
$serverRecord = "$Root\server.pid.json"
# Only one gate may own the admin-controlled process record and service port.
try { $gateLock = [IO.File]::Open("$Root\gate.lock", "OpenOrCreate", "ReadWrite", "None") }
catch { exit 1 }

$script:proc = $null
$script:lastBusy = Get-Date
$script:state = ""
$script:owner = ""          # holder the model is (being) served to
$script:firstSeen = @{}     # holder -> unix time it started wanting the card
$script:retryAt = @{}       # a broken model must not keep all other residents waiting
$script:turnSince = 0

function Now { [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
function Log($m) { Add-Content $log "$(Get-Date -Format s) $m" }
function LabelFor($holder) { if ($Cfg.models -and $Cfg.models.$holder -and $Cfg.models.$holder.label) { $Cfg.models.$holder.label } else { $holder } }
function Publish($state, $reason) {
  $key = "$state|$($script:owner)"
  if ($key -ne $script:stateKey) { Log "$state $reason $(if ($script:owner) { "[$($script:owner)]" })"; $script:since = Now }
  $script:stateKey = $key; $script:state = $state
  $at = Now
  $queue = @($script:firstSeen.GetEnumerator() | Where-Object { $_.Key -ne $script:owner -and $script:retryAt[$_.Key] -le $at } | Sort-Object Value, Key | ForEach-Object { [ordered]@{ holder = $_.Key; label = (LabelFor $_.Key); since = $_.Value } })
  $wait = if ($queue.Count) { [Math]::Max(0L, $at - $queue[0].since) } else { 0 }
  $minTurn = if ($null -ne $Cfg.handoff_after_s) { [int]$Cfg.handoff_after_s } else { 1800 }
  $minWait = if ($null -ne $Cfg.handoff_wait_s) { [int]$Cfg.handoff_wait_s } else { 900 }
  $ask = $state -eq "ready" -and $queue.Count -gt 0 -and $wait -ge $minWait -and $at - $script:turnSince -ge $minTurn
  $o = [ordered]@{ state = $state; reason = $reason; since = $script:since; updated = $at; url = $url; holder = $script:owner; queue = $queue
    turn_since = $(if ($state -eq "ready") { $script:turnSince } else { 0 })
    handoff_requested = $ask; longest_wait_s = $wait; retry_at = $script:retryAt }
  $path = "$Root\state.json"
  [IO.File]::WriteAllText("$path.tmp", ($o | ConvertTo-Json -Compress -Depth 4), [Text.Encoding]::UTF8)
  for ($i = 0; $i -lt 10; $i++) {
    try {
      if ([IO.File]::Exists($path)) { [IO.File]::Replace("$path.tmp", $path, "$path.bak") }
      else { [IO.File]::Move("$path.tmp", $path) }
      return
    } catch [IO.IOException] { Start-Sleep -Milliseconds 50 }
  }
  Log "could not refresh state, retrying next poll"
}

function OtherGpuMB {
  try {
    $own = if ($script:proc) { $script:proc.Id } else { -1 }
    $sum = 0
    foreach ($s in (Get-Counter '\GPU Process Memory(*)\Dedicated Usage' -ErrorAction Stop).CounterSamples) {
      if ($s.InstanceName -notmatch 'pid_(\d+)') { continue }
      $pid_ = [int]$Matches[1]
      if ($pid_ -eq $own) { continue }
      $p = Get-Process -Id $pid_ -ErrorAction SilentlyContinue
      if (-not $p -or $ignore -contains $p.ProcessName) { continue }
      $sum += $s.CookedValue
    }
    [math]::Round($sum / 1MB)
  } catch { 0 }
}

function BusyReason {
  foreach ($n in $busyNames) { if (Get-Process -Name $n -ErrorAction SilentlyContinue) { return "$n running" } }
  if ($DryRun) { return $null }
  $mb = OtherGpuMB
  if ($mb -gt $otherLimit) { return "other GPU use ${mb} MB" }
  return $null
}

# Refreshes $script:firstSeen from the lease files: every holder with a live lease, and when it started asking.
function ReadLeases {
  $live = @{}
  foreach ($f in (Get-ChildItem "$Root\lease" -Filter *.json -ErrorAction SilentlyContinue)) {
    try { $l = Get-Content $f.FullName -Raw | ConvertFrom-Json } catch { continue }
    $name = "$($l.holder)"
    if (-not $name -or $name -notmatch '^[a-z0-9_-]{1,32}$') { continue }
    $heartbeat = 0L
    if (-not [long]::TryParse([string]$l.heartbeat, [ref]$heartbeat)) { continue }
    $age = (Now) - $heartbeat
    if ($l.want -is [bool] -and $l.want -and $age -ge -2 -and $age -lt [int]$Cfg.lease_timeout_s) { $live[$name] = $true }
  }
  foreach ($k in @($script:firstSeen.Keys)) { if (-not $live.ContainsKey($k)) { $script:firstSeen.Remove($k) } }
  foreach ($k in $live.Keys) { if (-not $script:firstSeen.ContainsKey($k)) { $script:firstSeen[$k] = (Now) } }
}
function NextHolder {
  $at = Now
  foreach ($k in @($script:retryAt.Keys)) { if ($script:retryAt[$k] -le $at) { $script:retryAt.Remove($k) } }
  ($script:firstSeen.GetEnumerator() | Where-Object { -not $script:retryAt.ContainsKey($_.Key) } | Sort-Object Value, Key | Select-Object -First 1).Key
}

function ModelFor($holder) {
  $m = if ($Cfg.models -and $Cfg.models.$holder) { $Cfg.models.$holder } else { $Cfg }
  [ordered]@{ model = $m.model; mmproj = $m.mmproj; alias = $(if ($m.alias) { $m.alias } else { $holder }); ctx = $m.ctx; extra_args = @($m.extra_args) }
}

function Serving { $DryRun -and $script:dryServing -or ($script:proc -and -not $script:proc.HasExited) }
function Test-OwnedServer($record, $candidate) {
  return $candidate -and $record -and $candidate.Id -eq $record.id -and $candidate.Path -eq $Cfg.llama_server -and
    $candidate.StartTime.ToUniversalTime().Ticks -eq [long]$record.started
}

function StartModel($holder) {
  $script:cancelLoad = $false
  if ($DryRun) {
    if ($Cfg.dry_fail_holder -eq $holder) { return $false }
    $script:dryServing = $true; return $true
  }
  $m = ModelFor $holder
  $a = @("-m", $m.model, "--jinja", "-c", "$($m.ctx)", "--host", "127.0.0.1", "--port", "$port", "-a", $m.alias) + @($m.extra_args)
  if ($m.mmproj) { $a += @("--mmproj", $m.mmproj) }
  $script:proc = Start-Process -FilePath $Cfg.llama_server -ArgumentList $a -WindowStyle Hidden -PassThru -RedirectStandardError "$Root\llama.log"
  if (-not $script:proc) { return $false }
  try {
    $null = $script:proc.Handle
    @{ id = $script:proc.Id; started = "$($script:proc.StartTime.ToUniversalTime().Ticks)" } |
      ConvertTo-Json -Compress | Set-Content -LiteralPath $serverRecord -Encoding ASCII -ErrorAction Stop
  } catch { return $false }
  # A cold load (model not in the file cache, e.g. after the other agent's model was loaded) can take many minutes.
  $limit = if ($Cfg.load_timeout_s) { [int]$Cfg.load_timeout_s } else { 1800 }
  $t0 = Get-Date
  while (((Get-Date) - $t0).TotalSeconds -lt $limit) {
    Start-Sleep 1
    if ($script:proc.HasExited) { return $false }
    if (BusyReason) { $script:lastBusy = Get-Date; $script:cancelLoad = $true; return $false }
    ReadLeases
    if ((Test-Path "$Root\disabled") -or -not $script:firstSeen.ContainsKey($holder)) { $script:cancelLoad = $true; return $false }
    Publish "loading" ""  # keep state fresh through long cold starts
    try {
      Invoke-RestMethod "http://127.0.0.1:$port/health" -TimeoutSec 2 | Out-Null
      $bound = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop
      if (@($bound.OwningProcess) -contains $script:proc.Id) { return $true }
      return $false
    } catch {}
  }
  return $false
}

function StopModel {
  $script:dryServing = $false
  if ($script:proc) {
    if (-not $script:proc.HasExited) {
      $script:proc.Kill()
      if (-not $script:proc.WaitForExit(5000)) { throw "could not release owned model server" }
    }
    $script:proc.Dispose()
    Remove-Item -LiteralPath $serverRecord -ErrorAction SilentlyContinue
  }
  $script:proc = $null
}

# Recover an orphan only with the protected record, process start time and
# executable path. A recycled PID or another listener is left alone.
if (-not $DryRun) {
  if (Test-Path -LiteralPath $serverRecord) {
    try {
      $record = Get-Content -LiteralPath $serverRecord -Raw | ConvertFrom-Json -ErrorAction Stop
      $candidate = Get-Process -Id ([int]$record.id) -ErrorAction Stop
      $null = $candidate.Handle
      if (Test-OwnedServer $record $candidate) { $script:proc = $candidate; StopModel }
    } catch { Log "previous server identity unavailable" }
  }
  if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    Publish "disabled" "model port already in use"; exit 1
  }
}
Log "gate starting (dry=$DryRun busy=$($busyNames -join ',') idle=${idleNeeded}m)"
$loops = 0
try { while ($true) {
  $loops++
  if ($MaxLoops -and $loops -gt $MaxLoops) { StopModel; break }
  if (Test-Path "$Root\disabled") { if (Serving) { StopModel }; $script:owner = ""; Publish "disabled" "gate disabled by admin"; Start-Sleep 5; continue }

  $t = (Get-Item "$Root\gate.json" -ErrorAction SilentlyContinue).LastWriteTimeUtc
  if ($t -and $t -ne $cfgTime) {
    try { $Cfg = Get-Content "$Root\gate.json" -Raw | ConvertFrom-Json; Log "gate.json read again" } catch { Log "gate.json unreadable, keeping the old settings: $_" }
    $cfgTime = $t
  }
  ReadLeases
  $busy = BusyReason
  if ($busy) {
    $script:lastBusy = Get-Date
    if (Serving) { Log "preempted after $((Now) - $script:turnSince)s"; StopModel; Publish "preempted" $busy }
    elseif ($script:state -eq "preempted" -and $script:owner -and $script:firstSeen.ContainsKey($script:owner)) { Publish "preempted" $busy }   # until its runner notices
    else { $script:owner = ""; Publish "busy" $busy }
    Start-Sleep 3; continue
  }

  # The current holder keeps the card for as long as it wants it.
  if ($script:owner -and -not $script:firstSeen.ContainsKey($script:owner)) {
    if (Serving) { StopModel }
    Log "released by $($script:owner) after $(if ($script:state -eq 'ready') { (Now) - $script:turnSince } else { 0 })s"
    $script:owner = ""
  }
  if (-not $script:owner) {
    $next = NextHolder
    if (-not $next) { Publish "idle" ""; Start-Sleep 3; continue }
    $script:owner = $next
  }

  if (Serving) { Publish "ready" ""; Start-Sleep 3; continue }

  $quiet = ((Get-Date) - $script:lastBusy).TotalMinutes
  if ($quiet -lt $idleNeeded) { Publish "waiting" ("GPU quiet {0:N1}/{1} min" -f $quiet, $idleNeeded); Start-Sleep 3; continue }

  Publish "loading" ""
  if (StartModel $script:owner) {
    $script:turnSince = Now
    Log "lease served after $($script:turnSince - $script:firstSeen[$script:owner])s"
    Publish "ready" ""
  } else {
    StopModel
    if ($script:cancelLoad) { Publish "busy" "load cancelled" }
    else {
      $script:retryAt[$script:owner] = (Now) + 300
      Publish "busy" "model failed to load"
    }
    $script:owner = ""
  }
  Start-Sleep 3
} } finally {
  try { StopModel } finally { $gateLock.Dispose() }
}
