<#
  Turn-taking test for gpu-gate.ps1, in dry-run mode against a temporary folder (no model, no GPU needed).
  Usage: powershell -ExecutionPolicy Bypass -File test-gate.ps1
#>
$ErrorActionPreference = "Stop"
$root = Join-Path $env:TEMP "gate-test-$PID"
New-Item -ItemType Directory -Force "$root\lease" | Out-Null
@{ busy_process_names = @("NoSuchProcess_$PID"); ignore_gpu_processes = @(); other_gpu_mb = 999999; idle_minutes = 0; lease_timeout_s = 6; port = 8099
   handoff_after_s = 3; handoff_wait_s = 2; dry_fail_holder = "broken"
   llama_server = "none"; model = "a.gguf"; alias = "a"; ctx = 1; extra_args = @(); models = @{ gm = @{ model = "b.gguf"; alias = "gm"; ctx = 1; extra_args = @() } } } |
  ConvertTo-Json -Depth 5 | Set-Content "$root\gate.json" -Encoding ASCII
$gate = Start-Process powershell -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSScriptRoot\gpu-gate.ps1`"", "-DryRun", "-Root", "`"$root`"" -PassThru -WindowStyle Hidden
$fails = 0
function Lease($file, $holder, $want) {
  $json = @{ holder = $holder; want = $want; heartbeat = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() } | ConvertTo-Json -Compress
  # The dry-run reader may briefly have the lease open. Avoid a partial
  # heartbeat or a sharing violation while exercising the hand-off.
  $path = "$root\lease\$file"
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
function State { for ($i = 0; $i -lt 20; $i++) { try { return (Get-Content "$root\state.json" -Raw | ConvertFrom-Json) } catch { Start-Sleep -Milliseconds 200 } } }
function Check($cond, $msg) { if ($cond) { "  ok   $msg" } else { "  FAIL $msg  (state: $((State) | ConvertTo-Json -Compress -Depth 4))"; $script:fails++ } }
function Hold($sec, [scriptblock]$beat) { $end = (Get-Date).AddSeconds($sec); while ((Get-Date) -lt $end) { & $beat; Start-Sleep 1 } }
function Wait-GateState([scriptblock]$beat, [scriptblock]$expected) {
  # Gate polls include Windows counter reads, which can take several seconds
  # under load. Keep leases live until the expected transition is published.
  $deadline = (Get-Date).AddSeconds(30)
  do {
    & $beat
    if ($gate.HasExited) { throw "dry-run gate exited unexpectedly" }
    $current = State
    if (& $expected $current) { return $current }
    Start-Sleep -Seconds 1
  } while ((Get-Date) -lt $deadline)
  return $current
}
try {
  $tokens = $null; $parseErrors = $null
  $src = Get-Content "$PSScriptRoot\gpu-gate.ps1" -Raw
  $ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$tokens, [ref]$parseErrors)
  if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
  $node = $ast.Find({ param($n)
      $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq "Test-OwnedServer"
  }, $true)
  . ([scriptblock]::Create($node.Extent.Text))
  $Cfg = @{ llama_server = "fixture" }
  $candidate = @{ Id = 42; Path = "fixture"; StartTime = [DateTime]::UtcNow }
  $record = @{ id = 42; started = "$($candidate.StartTime.Ticks)" }
  Check (Test-OwnedServer $record $candidate) "an orphaned child is recognized by PID, path and start time"
  $candidate.Path = "different"
  Check (-not (Test-OwnedServer $record $candidate)) "an unrelated listener is never adopted"
  $candidate.Path = "fixture"; $candidate.StartTime = $candidate.StartTime.AddSeconds(1)
  Check (-not (Test-OwnedServer $record $candidate)) "PID reuse does not identify a previous child"
  $s = Wait-GateState {} { param($state) $state.state -eq "idle" }
  Check ($s.state -eq "idle" -and $s.holder -eq "") "idle with nobody asking"

  $s = Wait-GateState { Lease "lease.json" "inkling" $true } { param($state) $state.state -eq "ready" }
  Check ($s.state -eq "ready" -and $s.holder -eq "inkling") "first agent asks and is served"
  Check ($s.turn_since -gt 0 -and $s.longest_wait_s -eq 0 -and -not $s.handoff_requested) "no request to yield an uncontested turn"
  $turnStart = $s.turn_since

  $s = Wait-GateState { Lease "lease.json" "inkling" $true; Lease "gm.json" "gm" $true } { param($state) @($state.queue).Count -eq 1 }
  Check ($s.state -eq "ready" -and $s.holder -eq "inkling") "second agent asks; the first keeps the card"
  Check (@($s.queue).Count -eq 1 -and $s.queue[0].holder -eq "gm") "the second agent is listed as waiting"

  $s = Wait-GateState { Lease "lease.json" "inkling" $true; Lease "gm.json" "gm" $true } { param($state) $state.handoff_requested }
  Check ($s.holder -eq "inkling" -and $s.turn_since -eq $turnStart) "the request preserves the current turn"
  Check ($s.handoff_requested -and $s.longest_wait_s -ge 2) "after a long wait the gate requests a cooperative handoff"

  Lease "lease.json" "inkling" $false
  $s = Wait-GateState { Lease "gm.json" "gm" $true } { param($state) $state.state -eq "ready" -and $state.holder -eq "gm" }
  Check ($s.state -eq "ready" -and $s.holder -eq "gm" -and @($s.queue).Count -eq 0) "first agent says done; the card passes to the waiting agent"
  Check (-not $s.handoff_requested -and $s.turn_since -gt $turnStart) "the new holder starts with a fresh turn"

  $s = Wait-GateState { Lease "gm.json" "gm" $true; Lease "lease.json" "inkling" $true } { param($state) @($state.queue).Count -eq 1 }
  Check ($s.holder -eq "gm" -and $s.queue[0].holder -eq "inkling") "roles reversed: first agent now waits its turn"

  # gm stops heart-beating without releasing (crashed).
  $s = Wait-GateState { Lease "lease.json" "inkling" $true } { param($state) $state.state -eq "ready" -and $state.holder -eq "inkling" }
  Check ($s.state -eq "ready" -and $s.holder -eq "inkling") "a holder that goes silent loses the card after the lease timeout"

  Lease "lease.json" "inkling" $false
  $s = Wait-GateState {} { param($state) $state.state -eq "idle" }
  Check ($s.state -eq "idle" -and $s.holder -eq "") "idle again when everyone is done"
  $s = Wait-GateState { Lease "broken.json" "broken" $true } { param($state) $state.retry_at.broken -gt 0 }
  Check ($s.retry_at.broken -gt $s.updated) "a failed model load enters a bounded cooldown"
  $s = Wait-GateState { Lease "broken.json" "broken" $true; Lease "gm.json" "gm" $true } { param($state) $state.holder -eq "gm" -and $state.state -eq "ready" }
  Check ($s.holder -eq "gm" -and @($s.queue).Count -eq 0) "a failed load cannot strand healthy residents"
  "--- gate log"; Get-Content "$root\gate.log" | ForEach-Object { "  $_" }
} finally {
  Stop-Process -Id $gate.Id -Force -ErrorAction SilentlyContinue
  $target = (Resolve-Path -LiteralPath $root).Path
  $expected = Join-Path (Resolve-Path -LiteralPath $env:TEMP).Path "gate-test-$PID"
  if ($target -eq $expected) { Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction SilentlyContinue }
}
if ($fails) { "`n$fails FAILED"; exit 1 } else { "`nall good" }
