<#
  The search model for the agents' memories on Titan: turns text into vectors, on the processor only (the graphics card is the
  Titan-Model task's). Runs as LOCAL SERVICE, answers only this machine, and keeps nothing. Run as an administrator, once.
  The model file is a copy of the 6900XT's, so vectors from either machine are interchangeable:
    D:\Model\embed\Qwen3-Embedding-0.6B-Q8_0.gguf, SHA256 06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439
  Undo: Unregister-ScheduledTask Titan-Embedder, and take "embedding" out of each agent's thinker.json.
#>
$ErrorActionPreference = 'Stop'
$exe = 'D:\Model\llama\llama-server.exe'
$model = 'D:\Model\embed\Qwen3-Embedding-0.6B-Q8_0.gguf'
if ((Get-FileHash -LiteralPath $model).Hash -ne '06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439') { throw 'the model file is not the expected one' }
$run = "-m `"$model`" --embeddings --pooling last --alias qwen3-embedding-0.6b --device none -ngl 0 -c 4096 -b 4096 -ub 4096 " +
       "--threads 3 --host 127.0.0.1 --port 8081 --log-file `"D:\Model\logs\embedder.log`""
$action = New-ScheduledTaskAction -Execute $exe -Argument $run -WorkingDirectory (Split-Path $exe)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -Priority 8
$who = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount
Register-ScheduledTask -TaskName 'Titan-Embedder' -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Principal $who -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName 'Titan-Embedder'
foreach ($i in 1..40) {
  Start-Sleep -Milliseconds 500
  try { Invoke-RestMethod 'http://127.0.0.1:8081/health' -TimeoutSec 2 | Out-Null; 'search model ready on 127.0.0.1:8081'; return } catch {}
}
throw 'it did not start: see D:\Model\logs\embedder.log'
