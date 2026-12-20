<#
  CPU-only embedding server for the agent's memory (Qwen3-Embedding-0.6B via llama.cpp, port 8081).
  Installed at C:\ProgramData\Inkling\embedder.ps1; run as the agent user around each waking:
      & embedder.ps1 start    # idempotent; ~2 s to ready, ~1.4 GB RAM, no GPU memory
      & embedder.ps1 stop
  Sets $env:MIND_* for the current process on start, so a memory server launched afterwards inherits them.
#>
param([ValidateSet("start", "stop", "status")][string]$Action = "start", [scriptblock]$Heartbeat)
$Url = "http://127.0.0.1:8081"
$PidFile = "$env:USERPROFILE\status\embedder.pid"
$ServerExe = "C:\Program Files\llama.cpp\llama-server.exe"
function Healthy { try { Invoke-RestMethod "$Url/health" -TimeoutSec 2 | Out-Null; $true } catch { $false } }

if ($Action -eq "status") { if (Healthy) { "running" } else { "stopped" }; return }
$env:MIND_EMBED_URL = $null
if ($Action -eq "stop") {
  if (Test-Path -LiteralPath $PidFile) {
    $p = $null
    try {
      $record = Get-Content -LiteralPath $PidFile -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
      # A legacy PID alone cannot distinguish our fallback from a different server.
      if ($record.path -ne $ServerExe -or -not $record.started -or [int]$record.id -le 0) { return }
      $p = Get-Process -Id ([int]$record.id) -ErrorAction Stop
      # Pin the process before inspecting identity, then terminate through that same handle.
      if ($p.Handle -and -not $p.HasExited -and $p.Id -eq $record.id -and $p.Path -eq $ServerExe -and
          $p.StartTime.ToUniversalTime().Ticks -eq [long]$record.started) {
        $p.Kill()
        $null = $p.WaitForExit(5000)
      }
    } catch {
      # Stale or unreadable records never justify stopping a process by name or PID.
    } finally {
      if ($p) { $p.Dispose() }
      Remove-Item -LiteralPath $PidFile -ErrorAction SilentlyContinue
    }
  }
  return
}

if (-not (Healthy)) {
  New-Item -ItemType Directory -Force (Split-Path $PidFile) | Out-Null
  try {
    $p = Start-Process -FilePath $ServerExe -WindowStyle Hidden -PassThru -ErrorAction Stop `
    -RedirectStandardError "$env:USERPROFILE\logs\embedder.log" -ArgumentList @(
      "-m", "C:\ProgramData\Models\qwen3-embedding\Qwen3-Embedding-0.6B-Q8_0.gguf", "--embeddings", "--pooling", "last", "--alias", "qwen3-embedding-0.6b",
      "--device", "none", "-ngl", "0", "-c", "4096", "-b", "4096", "-ub", "4096", "--threads", "4",
      "--host", "127.0.0.1", "--port", "8081")
  } catch { "failed to start embedding server"; return }
  try {
    $null = $p.Handle
    @{ id = $p.Id; path = $ServerExe; started = "$($p.StartTime.ToUniversalTime().Ticks)" } |
      ConvertTo-Json -Compress | Set-Content -LiteralPath $PidFile -Encoding ASCII -ErrorAction Stop
  } catch {
    # A child whose identity could not be saved would leak after this wake.
    if (-not $p.HasExited) { $p.Kill() }
    "failed to record embedding server"
    return
  } finally { $p.Dispose() }
  $waiting = [Diagnostics.Stopwatch]::StartNew()
  $nextBeat = 0
  while ($waiting.Elapsed.TotalSeconds -lt 90 -and -not (Healthy)) {
    if ($Heartbeat -and $waiting.Elapsed.TotalSeconds -ge $nextBeat) {
      if ((& $Heartbeat) -eq $false) { "cancelled during startup"; return }
      $nextBeat = $waiting.Elapsed.TotalSeconds + 10
    }
    Start-Sleep -Milliseconds 500
  }
}
if (Healthy) {
  $env:MIND_EMBED_URL = "$Url/v1/embeddings"
  $env:MIND_EMBED_MODEL = "qwen3-embedding-0.6b"
  $env:MIND_EMBED_VERSION = "q8_0-last-v1"
  $env:MIND_EMBED_DIM = "1024"
  $env:MIND_EMBED_QUERY_PREFIX = "Instruct: Given a question or topic, retrieve the agent's relevant memories\nQuery: "
  "running"
} else { "failed to start (see logs\embedder.log)" }
