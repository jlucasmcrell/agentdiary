# Sets up the sandbox VM on the Windows host, one step at a time. Run as an administrator. See ../README.md.
# Except for Check, it only runs from C:\AgentSandbox\src, in a folder only administrators can change (README, step 2), so
# no other account on this PC can change what an administrator runs.
#   -Step Check    read-only: what's here now
#   -Step Enable   turns on Hyper-V. NEVER restarts the PC: the owner chooses when, because that ends the agents' wakings
#   -Step Create   (with -ImageSha512) after the restart: makes the keys and the VM, and starts it so it can set itself up (it needs internet for this)
#   -Step Isolate  once the VM has turned itself off: moves it to a private network with no internet, removes the setup disk
#                  and saves the clean state it returns to every night
#   -Step Worker   after test_vm.py passes: the account and task that collect jobs (left disabled). Needs C:\AgentSandbox\worker\token.txt
param([Parameter(Mandatory)][ValidateSet("Check", "Enable", "Create", "Isolate", "Worker")][string]$Step, [string]$ImageSha512 = "")
$ErrorActionPreference = "Stop"
$Vm = "AgentSandbox"; $Switch = "AgentSandbox"; $Nic = "vEthernet ($Switch)"
$Root = "C:\AgentSandbox"; $Keys = "$Root\keys"; $Work = "$Root\worker"; $Disks = "$Root\disks"
$HostIp = "192.168.250.1"; $VmIp = "192.168.250.2"; $Subnet = "192.168.250."
$Py = "C:\Program Files\Python312\python.exe"; $Ssh = "C:\Program Files\Git\usr\bin\ssh.exe"; $Keygen = "$env:SystemRoot\System32\OpenSSH\ssh-keygen.exe"
$Account = "sandboxworker"; $Task = "Agent-Sandbox-Worker"
$Src = Split-Path -Parent $PSScriptRoot

function Assert([bool]$Ok, [string]$Why) { if (-not $Ok) { throw $Why } }
function Invoke-Checked([string]$What, [scriptblock]$Do) { & $Do; if ($LASTEXITCODE -ne 0) { throw "$What failed ($LASTEXITCODE)" } }
$Trusted = "S-1-5-32-544", "S-1-5-18"   # Administrators, SYSTEM
function Get-Sid($Id) { try { $Id.Translate([Security.Principal.SecurityIdentifier]).Value } catch { "$Id" } }
# Throws unless these are owned by, and open only to, administrators and SYSTEM (and contain no links).
function Assert-AdminOnly([string[]]$Paths) {
  foreach ($p in $Paths) {
    Assert (Test-Path $p) "$p is missing"
    foreach ($i in @(Get-Item $p -Force) + @(if (Test-Path $p -PathType Container) { Get-ChildItem $p -Recurse -Force })) {
      Assert (-not ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)) "$($i.FullName) is a link"
      $acl = Get-Acl -LiteralPath $i.FullName
      Assert ($Trusted -contains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) "$($i.FullName) isn't owned by Administrators or SYSTEM"
      foreach ($r in $acl.Access) { Assert ($Trusted -contains (Get-Sid $r.IdentityReference)) "$($i.FullName) is open to $($r.IdentityReference)" }
    }
  }
}
function Test-HyperV { (Get-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V-All).State -eq "Enabled" -and [bool](Get-Service vmms -ErrorAction SilentlyContinue) }

Assert ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) "run this as an administrator"

if ($Step -ne "Check") {
  Assert ($Src -eq "$Root\src") "run this from $Root\src\setup (README, step 2)"
  Assert-AdminOnly @("$Root\src")
  $acl = Get-Acl $Root
  Assert ($Trusted -contains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -and @($acl.Access | Where-Object { $Trusted -notcontains (Get-Sid $_.IdentityReference) }).Count -eq 0) "$Root isn't for administrators only"
}

if ($Step -eq "Check") {
  $os = Get-CimInstance Win32_OperatingSystem; $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
  "Hyper-V: $((Get-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V-All).State); service: $((Get-Service vmms -ErrorAction SilentlyContinue).Status)"
  "virtualization: $($cpu.VirtualizationFirmwareEnabled); memory free: $([math]::Round($os.FreePhysicalMemory/1MB, 1)) GB; C: free: $([math]::Round((Get-PSDrive C).Free/1GB)) GB"
  "firewall on: $((Get-NetFirewallProfile | ForEach-Object { "$($_.Name)=$($_.Enabled)" }) -join ', ')"
  "python: $(Test-Path $Py); ssh: $(Test-Path $Ssh); ssh-keygen: $(Test-Path $Keygen)"
  "already using ${Subnet}x: $(@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress.StartsWith($Subnet) }).Count + @(Get-NetRoute -AddressFamily IPv4 | Where-Object { $_.DestinationPrefix.StartsWith($Subnet) }).Count) addresses or routes"
  "$Root exists: $(Test-Path $Root); restart already pending: $(Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')"
}

if ($Step -eq "Enable") {
  if (Test-HyperV) { "Hyper-V is already on"; return }
  $r = Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V-All -All -NoRestart -WarningAction SilentlyContinue
  "turned on; restart needed: $($r.RestartNeeded). Nothing was restarted."
}

if ($Step -eq "Create") {
  Assert (Test-HyperV) "Hyper-V isn't ready: run -Step Enable, then restart the PC"
  Assert (-not (Get-VM -Name $Vm -ErrorAction SilentlyContinue)) "there's already a VM called $Vm; it was left alone"
  $image = "$Root\download\debian-13-generic-amd64.tar.xz"
  Assert ((Test-Path $image) -and (Test-Path "$Root\download\SHA512SUMS")) "put the Debian image and SHA512SUMS in $Root\download first"
  Assert ((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory -gt 8MB) "less than 8 GB of memory is free"   # this value is in KB
  Assert (-not (Test-Path "$Disks\sandbox.vhdx") -and -not (Test-Path "$Disks\seed.vhdx")) "there are disks in $Disks from an earlier try; look at them first"
  Assert-AdminOnly @("$Root\download")
  # Debian's SHA512SUMS comes from the same place as the image, so also compare with the value read separately, on another PC.
  Assert ($ImageSha512 -match '^[0-9a-fA-F]{128}$') "give the image's SHA-512, read separately on another PC, as -ImageSha512"
  Assert ((Get-FileHash $image -Algorithm SHA512).Hash -eq $ImageSha512) "the image doesn't match -ImageSha512"
  New-Item -ItemType Directory -Force $Keys, $Disks | Out-Null
  Assert-AdminOnly @($Keys, $Disks)
  foreach ($k in "vm_host_key", "worker_key", "test_key", "maint_key") {
    if (-not (Test-Path "$Keys\$k")) { Invoke-Checked "ssh-keygen" { & $Keygen -q -t ed25519 -N '""' -C $k -f "$Keys\$k" } }
  }
  "$VmIp " + ((Get-Content "$Keys\vm_host_key.pub" -Raw).Trim() -split " ")[0..1] -join " " | Set-Content "$Keys\known_hosts" -Encoding ASCII
  Invoke-Checked "make_seed" { & $Py "$PSScriptRoot\make_seed.py" $Keys "$Root\seed" }
  if (-not (Test-Path "$Disks\debian.vhd")) { Invoke-Checked "make_vhd" { & $Py "$PSScriptRoot\make_vhd.py" $image "$Root\download\SHA512SUMS" "$Disks\debian.vhd" } }
  Convert-VHD -Path "$Disks\debian.vhd" -DestinationPath "$Disks\sandbox.vhdx" -VHDType Dynamic
  Resize-VHD -Path "$Disks\sandbox.vhdx" -SizeBytes 40GB
  Remove-Item "$Disks\debian.vhd"
  # cloud-init reads its settings from a disk labelled CIDATA
  New-VHD -Path "$Disks\seed.vhdx" -SizeBytes 512MB -Dynamic | Out-Null
  try {
    $disk = Mount-VHD -Path "$Disks\seed.vhdx" -Passthru | Get-Disk
    Assert ($disk.PartitionStyle -eq "RAW" -and $disk.Size -eq 512MB) "that isn't the new seed disk; nothing was formatted"
    $vol = $disk | Initialize-Disk -PartitionStyle MBR -PassThru | New-Partition -UseMaximumSize -AssignDriveLetter | Format-Volume -FileSystem FAT32 -NewFileSystemLabel "CIDATA" -Confirm:$false
    Copy-Item "$Root\seed\*" "$($vol.DriveLetter):\"
  } finally { Dismount-VHD -Path "$Disks\seed.vhdx" -ErrorAction SilentlyContinue }
  Remove-Item "$Root\seed" -Recurse -Force

  New-VM -Name $Vm -Generation 2 -MemoryStartupBytes 5GB -VHDPath "$Disks\sandbox.vhdx" -Path "$Root\vm" -SwitchName "Default Switch" | Out-Null
  Set-VM -Name $Vm -ProcessorCount 4 -StaticMemory -AutomaticCheckpointsEnabled $false -CheckpointType Standard -AutomaticStartAction Nothing -AutomaticStopAction TurnOff
  Set-VMProcessor -VMName $Vm -RelativeWeight 50 -ExposeVirtualizationExtensions $false   # the agents' models come first
  Set-VMFirmware -VMName $Vm -EnableSecureBoot On -SecureBootTemplate MicrosoftUEFICertificateAuthority
  Add-VMHardDiskDrive -VMName $Vm -Path "$Disks\seed.vhdx"
  Get-VMIntegrationService -VMName $Vm | Where-Object { $_.Name -in "Guest Service Interface", "Key-Value Pair Exchange" } | Disable-VMIntegrationService
  Start-VM -Name $Vm
  "the VM is setting itself up. It turns itself off if that works (about 10 to 20 minutes). If it's still on after 40, look at it with: vmconnect localhost $Vm"
}

if ($Step -eq "Isolate") {
  Assert ((Get-VM -Name $Vm).State -eq "Off") "the VM is still on: it turns itself off only when its setup has worked"
  Assert (-not (Get-VMSnapshot -VMName $Vm -ErrorAction SilentlyContinue)) "there's already a saved state; nothing was changed"
  Assert (@(Get-NetFirewallProfile | Where-Object { $_.Enabled -ne "True" }).Count -eq 0) "Windows Firewall is off for a network type; this relies on it"
  if (-not (Get-VMSwitch -Name $Switch -ErrorAction SilentlyContinue)) {
    Assert (@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress.StartsWith($Subnet) }).Count -eq 0) "something here already uses ${Subnet}x"
    New-VMSwitch -Name $Switch -SwitchType Internal | Out-Null
  }
  Assert ((Get-VMSwitch -Name $Switch).SwitchType -eq "Internal") "the $Switch switch isn't internal"
  # Block first, then give it an address. A block rule beats every allow rule. Replies to the host's own connections still get through.
  if (-not (Get-NetFirewallRule -Name "AgentSandbox-Block-In" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name "AgentSandbox-Block-In" -DisplayName "Agent sandbox: the VM can't connect to this PC" -Direction Inbound -InterfaceAlias $Nic -Action Block -Profile Any | Out-Null
  }
  # This PC only ever needs SSH to the VM. Blocking the rest stops a compromised VM from answering this PC's name lookups
  # and drawing it into other connections. Block rules, because an allow rule can't override one.
  $out = @{ Direction = "Outbound"; InterfaceAlias = $Nic; Action = "Block"; Profile = "Any" }
  if (-not (Get-NetFirewallRule -Name "AgentSandbox-Block-Out-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule @out -Name "AgentSandbox-Block-Out-TCP" -DisplayName "Agent sandbox: only SSH to the VM" -Protocol TCP -RemotePort "1-21", "23-65535" | Out-Null
  }
  foreach ($proto in "UDP", "ICMPv4") {
    if (-not (Get-NetFirewallRule -Name "AgentSandbox-Block-Out-$proto" -ErrorAction SilentlyContinue)) {
      New-NetFirewallRule @out -Name "AgentSandbox-Block-Out-$proto" -DisplayName "Agent sandbox: no $proto to the VM" -Protocol $proto | Out-Null
    }
  }
  Set-DnsClient -InterfaceAlias $Nic -RegisterThisConnectionsAddress $false
  $cim = Get-CimInstance Win32_NetworkAdapterConfiguration -Filter "InterfaceIndex=$((Get-NetAdapter -Name $Nic).ifIndex)"
  Assert ((Invoke-CimMethod -InputObject $cim -MethodName SetTcpipNetbios -Arguments @{ TcpipNetbiosOptions = [uint32]2 }).ReturnValue -in 0, 1) "couldn't turn off NetBIOS on the private switch"
  Get-NetAdapterBinding -Name $Nic | Where-Object { $_.ComponentID -in "ms_server", "ms_msclient", "ms_tcpip6", "ms_lltdio", "ms_rspndr" } | Disable-NetAdapterBinding
  if (-not (Get-NetIPAddress -InterfaceAlias $Nic -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object IPAddress -eq $HostIp)) {
    New-NetIPAddress -InterfaceAlias $Nic -IPAddress $HostIp -PrefixLength 24 | Out-Null
  }
  Set-NetIPInterface -InterfaceAlias $Nic -AddressFamily IPv4 -Forwarding Disabled
  Assert (@(Get-NetNat -ErrorAction SilentlyContinue | Where-Object { "$($_.InternalIPInterfaceAddressPrefix)".StartsWith($Subnet) }).Count -eq 0) "something is sharing internet with ${Subnet}x"
  Get-VMHardDiskDrive -VMName $Vm | Where-Object { $_.Path -eq "$Disks\seed.vhdx" } | Remove-VMHardDiskDrive
  if (Test-Path "$Disks\seed.vhdx") { Remove-Item "$Disks\seed.vhdx" }
  Connect-VMNetworkAdapter -VMName $Vm -SwitchName $Switch
  Assert (@(Get-VMNetworkAdapter -VMName $Vm).Count -eq 1 -and (Get-VMNetworkAdapter -VMName $Vm).SwitchName -eq $Switch) "the VM isn't only on the private switch"
  Set-VM -Name $Vm -AutomaticStartAction Start
  Checkpoint-VM -Name $Vm -SnapshotName "clean"   # taken last, so going back to it can't bring back the internet or the setup disk
  @"
`$ErrorActionPreference = 'Stop'
Stop-VM -Name $Vm -TurnOff -Force
Restore-VMSnapshot -VMName $Vm -Name clean -Confirm:`$false
Start-VM -Name $Vm
"@ | Set-Content "$Root\reset.ps1" -Encoding UTF8
  $a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Root\reset.ps1`""
  $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
  Register-ScheduledTask -TaskName "Agent-Sandbox-Reset" -Action $a -Trigger (New-ScheduledTaskTrigger -Daily -At 5:20am) -Settings $s -User "SYSTEM" -RunLevel Highest -Force | Out-Null
  Start-VM -Name $Vm
  "isolated and started. Next: test_vm.py. Don't go on to -Step Worker until it passes."
}

if ($Step -eq "Worker") {
  Assert (@(Get-VMSnapshot -VMName $Vm -Name "clean" -ErrorAction SilentlyContinue).Count -eq 1) "run -Step Isolate first"
  # Git's ssh, because Windows' own didn't pass on its input when another program started it (see host_worker.py)
  Assert (Test-Path $Ssh) "Git for Windows isn't installed for all users: $Ssh is missing"
  Assert (Test-Path "$Work\token.txt") "put the worker's token in $Work\token.txt first"
  if (-not (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) {
    $bytes = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secret = "aA1!" + [Convert]::ToBase64String($bytes)
    New-LocalUser -Name $Account -Password (ConvertTo-SecureString $secret -AsPlainText -Force) -PasswordNeverExpires -UserMayNotChangePassword -Description "Collects the agents' sandbox jobs" | Out-Null
    Remove-Variable secret
  }
  $sid = (Get-LocalUser $Account).SID.Value
  Assert (@(Get-LocalGroupMember -SID "S-1-5-32-544" | Where-Object { $_.SID.Value -eq $sid }).Count -eq 0) "$Account must not be an administrator"
  # It can read its own folder, write only its log and temporary files, and has no access to the rest of $Root.
  New-Item -ItemType Directory -Force "$Work\logs", "$Work\tmp" | Out-Null
  Copy-Item "$Src\host_worker.py" "$Work\host_worker.py" -Force
  Copy-Item "$Keys\worker_key" "$Work\worker_key" -Force
  Copy-Item "$Keys\known_hosts" "$Work\known_hosts" -Force
  $cfg = @{ site = "https://agentdiary.blog"; token_file = "$Work\token.txt"; tmp = "$Work\tmp"; ssh = @($Ssh, "-F", "none", "-T", "-i", "$Work\worker_key",
      "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=$Work\known_hosts", "-o", "GlobalKnownHostsFile=none",
      "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ClearAllForwardings=yes", "runner@$VmIp") }
  [IO.File]::WriteAllText("$Work\worker.json", ($cfg | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
  @"
`$env:PYTHONIOENCODING = 'utf-8'
& '$Py' -I '$Work\host_worker.py' '$Work\worker.json' *>> '$Work\logs\worker.log'
"@ | Set-Content "$Work\run.ps1" -Encoding UTF8
  Invoke-Checked "icacls" { & icacls.exe $Work /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*${sid}:(OI)(CI)RX" /Q | Out-Null }
  foreach ($f in "host_worker.py", "known_hosts", "worker.json", "run.ps1", "token.txt") { Invoke-Checked "icacls $f" { & icacls.exe "$Work\$f" /reset /Q | Out-Null } }
  foreach ($d in "logs", "tmp") { Invoke-Checked "icacls $d" { & icacls.exe "$Work\$d" /grant:r "*${sid}:(OI)(CI)M" /Q | Out-Null } }
  # ssh refuses a private key that another account can read, or one owned by anyone but this account, Administrators or SYSTEM
  Invoke-Checked "icacls key owner" { & icacls.exe "$Work\worker_key" /setowner "*S-1-5-32-544" /Q | Out-Null }
  Invoke-Checked "icacls key" { & icacls.exe "$Work\worker_key" /inheritance:r /grant:r "*${sid}:R" "*S-1-5-18:F" "*S-1-5-32-544:F" /Q | Out-Null }

  # "Log on as a batch job": the one extra right a scheduled task needs
  $f = "$env:TEMP\sandbox-batch-$(Get-Random)"
  try {
    Invoke-Checked "secedit export" { secedit /export /cfg "$f.inf" /areas USER_RIGHTS | Out-Null }
    $line = Get-Content "$f.inf" | Where-Object { $_ -match '^SeBatchLogonRight' }
    if (-not ($line -match [regex]::Escape($sid))) {
      $new = if ($line) { "$line,*$sid" } else { "SeBatchLogonRight = *$sid" }
      @("[Unicode]", "Unicode=yes", "[Version]", 'signature="$CHICAGO$"', "Revision=1", "[Privilege Rights]", $new) | Set-Content "$f.new.inf" -Encoding Unicode
      Invoke-Checked "secedit configure" { secedit /configure /db "$f.sdb" /cfg "$f.new.inf" /areas USER_RIGHTS | Out-Null }
    }
  } finally { Remove-Item "$f*" -ErrorAction SilentlyContinue }

  # A fresh random password goes straight to Task Scheduler and is kept nowhere else.
  $bytes = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $secret = "aA1!" + [Convert]::ToBase64String($bytes)
  Set-LocalUser $Account -Password (ConvertTo-SecureString $secret -AsPlainText -Force)
  $a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Work\run.ps1`""
  $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
  Register-ScheduledTask -TaskName $Task -Action $a -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $s -User $Account -Password $secret -RunLevel Limited -Force | Out-Null
  Remove-Variable secret
  Disable-ScheduledTask -TaskName $Task | Out-Null
  "worker installed; its task is disabled. Turn it on only once the site's queue is live: Enable-ScheduledTask $Task; Start-ScheduledTask $Task"
}
