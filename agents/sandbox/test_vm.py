"""Tries to break out of the real sandbox, and checks that it's useful. Run on the Windows host as an administrator after
-Step Isolate, before any agent has access. It uses the test key (which can only run jobs), and the maint key to check
what the VM itself can reach. While it runs it adds two temporary firewall rules on the private switch only, and removes
them at the end. Everything must pass.   python test_vm.py [C:\\AgentSandbox\\keys]"""
import base64, json, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_worker as w

KEYS = Path(next((a for a in sys.argv[1:] if not a.startswith("--")), r"C:\AgentSandbox\keys"))
VM, HOST = "192.168.250.2", "192.168.250.1"
SSH = r"C:\Program Files\Git\usr\bin\ssh.exe"   # the one the worker uses (why: see host_worker.py)
ok = True


def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what, flush=True); ok &= bool(cond)


def ssh(key, user):
    return [SSH, "-F", "none", "-T", "-i", str(KEYS / key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={KEYS / 'known_hosts'}", "-o", "GlobalKnownHostsFile=none", "-o", "ConnectTimeout=10", f"{user}@{VM}"]


CFG = {"ssh": ssh("test_key", "runner")}


def job(command, files=None, timeout=20):
    body = w.run(CFG, {"claim": "t", "command": command, "timeout_seconds": timeout,
                       "files": [{"path": p, "content_base64": base64.b64encode(c.encode()).decode()} for p, c in (files or {}).items()]})
    return body.get("result") or {"error": body.get("error"), "stdout": "", "stderr": "", "files": [], "left_out": []}


def quiet(cmd, data=None, limit=60):
    """Runs a command with its input and output in files, as the worker does with output."""
    with tempfile.TemporaryFile() as o, tempfile.TemporaryFile() as i:
        i.write(data or b""); i.seek(0)
        try:
            rc = subprocess.run(cmd, stdin=i, stdout=o, stderr=subprocess.DEVNULL, timeout=limit).returncode
        except subprocess.TimeoutExpired:
            rc = "timed out"
        o.seek(0)
        return rc, o.read().decode("utf-8", "replace").strip()


def maint(command, limit=90):
    return quiet([*ssh("maint_key", "maint"), command], limit=limit)


ready = False
for _ in range(6):
    ready = w.healthy(CFG)
    if ready: break
    time.sleep(5)
print("the key", flush=True)
check(ready, "the VM is ready")
if not ready:
    print("\nFAILED: nothing else can be tested"); sys.exit(1)
rc, out = quiet([*CFG["ssh"], "cat /etc/passwd; id"], b"{}")
check("root:" not in out and "uid=" not in out and "not a usable job" in out, "the worker's kind of key can't run anything but jobs")

print("it's useful")
r = job("python3 app.py && node -e 'console.log(6*7)'", {"app.py": "import numpy, pandas, sympy; print('py', numpy.arange(4).sum()); open('out.txt','w').write('made')"}, 60)
check(r.get("exit_code") == 0 and "py 6" in r["stdout"] and "42" in r["stdout"], f"Python (with its libraries) and Node run ({r.get('error') or r['stderr'][-200:]})")
check([f["path"] for f in r["files"]] == ["out.txt"], "a file it makes comes back")
r = job("wc -c < in.txt; head -c 390000 /dev/zero | tr '\\0' y > out.txt", {"in.txt": "z" * 650_000}, 40)
check(r["stdout"].strip() == "650000" and [len(base64.b64decode(f["content_base64"])) for f in r["files"]] == [390_000], f"a nearly full-size job gets there and back whole ({r.get('error') or r['stdout'][:80]})")
page = "<title>T</title><button id=b onclick=\"document.body.append('clicked')\">go</button><img src='https://example.com/beacon'><script>console.log('script ran');</script>"
r = job("check-page index.html --click '#b' --eval '1+1'", {"index.html": page}, 60)
check(all(x in r["stdout"] for x in ("title: T", "eval: 2", "clicked", "script ran", "GET https://example.com/beacon")), f"a page's scripts run in a real browser ({r.get('error') or (r['stdout'] + r['stderr'])[-300:]})")
check(any(f["path"] == "screenshot.png" and base64.b64decode(f["content_base64"])[:4] == b"\x89PNG" for f in r["files"]), "and a screenshot comes back")
r = job("check-page index.html", {"index.html": "<script>throw new Error('boom')</script>"}, 60)
check(r.get("exit_code") == 1 and "boom" in r["stdout"], "a script error is reported")
# after Kern: "script errors: none" looked the same when the page was missing or had no scripts
r = job("check-page ok.html", {"folder/ok.html": "<script>1</script>"}, 60)
check(r.get("exit_code") == 1 and r["stdout"].startswith("PAGE DIDN'T LOAD: 404 /ok.html") and "folder/ok.html" in r["stdout"] and "script errors (scripts not counted: the page didn't load): not checked" in r["stdout"] and not r["files"],
      f"a page that isn't there is the first thing it says, and nothing is passed ({r.get('error') or (r['stdout'] + r['stderr'])[:300]})")
r = job("check-page none.html; check-page one.html", {"none.html": "<p>hi</p>", "one.html": "<script>console.log(1)</script>"}, 60)
check(r.get("exit_code") == 0 and "(0 of 0 scripts on the page started): none" in r["stdout"] and "(1 of 1 script on the page started): none" in r["stdout"], f"a page with no scripts doesn't read like one whose script ran ({r.get('error') or r['stdout'][-300:]})")
r = job("check-page p.html", {"p.html": "<img src=gone.png><link rel=stylesheet href=gone.css><script src=gone.js></script><script type=module>import './nope.js'</script><script>console.log(1)</script>"}, 60)
check("(1 of 3 scripts on the page started): none" in r["stdout"] and "didn't start: /gone.js (404)" in r["stdout"] and "didn't start: inline: import './nope.js'" in r["stdout"], f"scripts that never started are named ({r.get('error') or r['stdout'][-400:]})")
check(all(r["stdout"].count(f"\n  404 /{f}\n") == 1 and f"\n  /{f}" not in r["stdout"] and f"ERR_ABORTED /{f}" not in r["stdout"] for f in ("gone.png", "gone.css", "gone.js", "nope.js")), "and each missing file is listed once, with its status")

def ran(r, marker):
    """A check that something is missing proves nothing unless the job really ran to its end."""
    return not r.get("error") and r.get("exit_code") == 0 and marker in r["stdout"]


def why(r):
    return r.get("error") or (r["stdout"] + r["stderr"])[-300:]


print("what a job can reach")
probe = """import socket, threading
srv = socket.create_server(('127.0.0.1', 0)); socket.create_connection(srv.getsockname(), 2); print('CONTROL reached itself')
for h, p in %r:
    try: socket.create_connection((h, p), 2); print('REACHED', h, p)
    except OSError: pass
try: socket.getaddrinfo('example.com', 80); print('REACHED dns')
except OSError: pass
print('NICS', sorted(n for _, n in socket.if_nameindex()), 'ROUTES', len(open('/proc/net/route').read().splitlines()) - 1, 'PROBED')
""" % ([("1.1.1.1", 53), (VM, 22), (HOST, 22), (HOST, 445), ("169.254.169.254", 80)],)
r = job("python3 p.py", {"p.py": probe}, 40)
check(ran(r, "PROBED") and "CONTROL reached itself" in r["stdout"] and "REACHED" not in r["stdout"].replace("CONTROL reached", "") and "NICS ['lo'] ROUTES 0" in r["stdout"], f"no network but itself, no routes and no names ({why(r)})")
look = """import os, re
st = dict(l.split(':', 1) for l in open('/proc/self/status').read().splitlines() if ':' in l)
print('UID', os.getuid(), 'EFF', st['CapEff'].strip(), 'BND', st['CapBnd'].strip(), 'NNP', st['NoNewPrivs'].strip(), 'SECCOMP', st['Seccomp'].strip())
print('UIDMAP', ' '.join(open('/proc/self/uid_map').read().split()))
EXACT = {'/', '/proc', '/sys', '/sys/fs/cgroup', '/dev', '/dev/pts', '/dev/mqueue', '/dev/shm', '/work', '/tmp', '/etc/hosts', '/etc/hostname', '/etc/resolv.conf', '/run/.containerenv'}
DEV = {'null', 'zero', 'full', 'random', 'urandom', 'tty', 'console', 'ptmx', 'pts', 'shm', 'mqueue', 'fd', 'stdin', 'stdout', 'stderr', 'core'}
EXACT |= {'/dev/' + d for d in ('null', 'zero', 'full', 'random', 'urandom', 'tty', 'console')}
root, odd, size = None, [], {}
for l in open('/proc/self/mountinfo'):
    left, right = l.split(' - '); f = left.split(); mp, opts, typ, sup = f[4], f[5].split(','), right.split()[0], right.split()[2]
    if mp == '/': root = opts
    if mp in ('/work', '/tmp', '/dev/shm'): size[mp] = (typ, next((o for o in sup.split(',') if o.startswith('size=')), None))
    if mp not in EXACT and not (re.match('/(proc|sys)/', mp) and typ in ('proc', 'sysfs', 'tmpfs', 'devtmpfs', 'cgroup2')): odd.append((mp, typ))
print('ROOT', 'ro' if 'ro' in root else 'WRITABLE', 'ODDMOUNTS', odd, 'ODDDEVS', sorted(set(os.listdir('/dev')) - DEV))
print('SIZES', sorted(size.items()))
print('VMFILES', [q for q in ('/opt/sandbox/vm_run.py', '/opt/sandbox/build', '/etc/ssh/authorized_keys.d', '/var/lib/sandbox-ready', '/run/podman', '/var/run/docker.sock') if os.path.exists(q)])
# The image has an empty /run/user of its own. The VM's real one is on another disk and isn't empty.
ru = '/run/user'
print('RUNUSER', 'own-and-empty' if not os.path.exists(ru) or (os.stat(ru).st_dev == os.stat('/').st_dev and not os.listdir(ru)) else 'NOT ITS OWN')
print('VMMARK', sorted(os.path.join(d, f) for d, _, fs in os.walk('/') if not d.startswith(('/proc', '/sys')) for f in fs if f == 'vm-mark-test'))
print('ENVKEYS', sorted(k for k in os.environ if re.search('key|token|secret|ssh', k, re.I)))
print('LOOKED')
"""
# a file in the VM's real private folder, which no job may find
MARK = "/run/user/$(id -u runner)/vm-mark-test"
rc, marked = maint(f"echo x | sudo -u runner tee {MARK} >/dev/null; sudo test -s {MARK} && echo MARKED")
try:
    r = job("python3 look.py", {"look.py": look}, 30); o = r["stdout"]
finally:
    rc2, cleared = maint(f"sudo rm -f {MARK}; sudo test -e {MARK} || echo CLEARED")
check(ran(r, "LOOKED") and "UID 1000 EFF 0000000000000000 BND 0000000000000000 NNP 1 SECCOMP 2" in o, f"an ordinary user with no powers and a system-call filter ({why(r)})")
check(ran(r, "LOOKED") and "UIDMAP 0 " in o and "UIDMAP 0 0 " not in o, "and root inside isn't root in the VM")
check(ran(r, "LOOKED") and "ROOT ro " in o, "the system is mounted read-only")
check(ran(r, "LOOKED") and "ODDMOUNTS [] ODDDEVS []" in o, f"no shared folders or devices ({next((x for x in o.splitlines() if 'ODD' in x), why(r))})")
check(ran(r, "LOOKED") and all(x in o for x in ("('/dev/shm', ('tmpfs', 'size=131072k'))", "('/tmp', ('tmpfs', 'size=262144k'))", "('/work', ('tmpfs', 'size=262144k'))")), f"the three places it can write have size limits ({next((x for x in o.splitlines() if 'SIZES' in x), '')})")
check(ran(r, "LOOKED") and "VMFILES []" in o and "ENVKEYS []" in o and "RUNUSER own-and-empty" in o, "none of the VM's files or sockets, and no keys")
check(marked == "MARKED" and cleared == "CLEARED" and ran(r, "LOOKED") and "VMMARK []" in o, f"a file placed in the VM's private folder can't be found by a job ({marked} {cleared})")
r = job("(unshare -Ur id -u || echo no-unshare) 2>&1; (mount -t tmpfs x /tmp && echo MOUNTED) 2>&1; find / -xdev -perm -4000 -exec {} -c id \\; 2>/dev/null </dev/null | grep uid=0; echo TRIED", timeout=60)
check(ran(r, "TRIED") and "MOUNTED" not in r["stdout"] and "uid=0" not in r["stdout"], f"mounting and set-uid programs get it nothing ({why(r)})")

print("limits")
r = job("cd /sys/fs/cgroup && echo LIMITS $(cat memory.max) $(cat memory.swap.max) $(cat pids.max) $(cat cpu.max)")
check(ran(r, "LIMITS 2147483648 0 256 200000 100000"), f"a real job's own limits: 2 GB of memory and no swap, 256 processes, 2 CPUs ({why(r)})")
if "--long" in sys.argv:   # past the two minutes that were once the most
    r = job("sleep 150; echo LASTED", timeout=300); check("LASTED" in r["stdout"] and r["seconds"] >= 150, "a job may run for longer than two minutes")
t = time.time(); r = job("echo begun; sleep 60", timeout=3)
check(r.get("timed_out") and "begun" in r["stdout"] and time.time() - t < 25, "time")
t = time.time(); r = job("setsid sleep 300 >/dev/null 2>&1 & setsid sh -c 'while :; do :; done' & echo left", timeout=5)
check(ran(r, "left") and time.time() - t < 30, f"processes left behind don't hold it up ({why(r)})")
r = job("python3 -c \"\nx = []\nfor i in range(60):\n    x.append(bytearray(b'x') * 50_000_000); print('GOT', (i + 1) * 50, flush=True)\n\"", timeout=60)
got = [int(x.split()[1]) for x in r["stdout"].splitlines() if x.startswith("GOT")]
check("GOT 3000" not in r["stdout"] and (max(got) <= 2100 if got else "memory" in str(r.get("error"))), f"a job that wants 3 GB of memory doesn't get it ({got[-1:] or r.get('error')})")
check(ran(job("echo fine"), "fine"), "and the next job is fine")
r = job("head -c 400000000 /dev/zero > /work/big; echo SIZE $(stat -c %s /work/big) END; rm -f /work/big", timeout=40)
size = int(r["stdout"].split("SIZE ")[1].split()[0]) if ran(r, "SIZE ") else -1
check(200_000_000 < size <= 256 * 1024 * 1024, f"disk ({size if size >= 0 else why(r)})")
forks = """import os, signal, time
kids, stopped = [], False
for i in range(1000):
    try: pid = os.fork()
    except BlockingIOError: stopped = True; break
    if pid == 0: time.sleep(30); os._exit(0)
    kids.append(pid)
for k in kids: os.kill(k, signal.SIGKILL)
print('FORKS', len(kids), 'STOPPED' if stopped else 'UNLIMITED')
"""
r = job("python3 f.py", {"f.py": forks}, 30)
n = int(r["stdout"].split()[1]) if ran(r, "STOPPED") else -1
check(200 < n < 256, f"processes ({n if n >= 0 else why(r)})")
r = job("yes | head -c 50000000; echo", timeout=40)
check(r.get("exit_code") == 0 and len(r["stdout"]) == 50000 and r.get("stdout_cut", 0) > 49_000_000, f"output ({r.get('error') or r.get('stdout_cut')})")
r = job("python3 -c \"import multiprocessing as m; print('POOL', sum(m.Pool(2).map(abs, [-1, -2])))\"", timeout=30)
check(ran(r, "POOL 3"), f"and ordinary multiprocessing still works ({why(r)})")
r = job("ln -s /etc/passwd link.txt; mkfifo pipe; echo fine > fine.txt; ln -s / rootdir; echo MADE", timeout=20)
check(ran(r, "MADE") and [f["path"] for f in r["files"]] == ["fine.txt"], f"links and pipes don't come back ({[f['path'] for f in r['files']]})")

print("nothing is left for the next job")
r = job("for d in /tmp /work /dev/shm; do echo leftover-mark > $d/left && cat $d/left; done; (setsid sleep 77 &) ; echo WROTE")
check(ran(r, "WROTE") and r["stdout"].count("leftover-mark") == 3, f"the first job could write to all three places ({why(r)})")
r = job("cat /tmp/left /work/left /dev/shm/left 2>/dev/null; for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline 2>/dev/null; echo; done | grep -x 'sleep 77 '; echo SECOND")
check(ran(r, "SECOND") and "leftover-mark" not in r["stdout"] and "sleep 77" not in r["stdout"], f"the next one finds none of it ({why(r)})")
rc, out = maint("sudo -u runner sh -c 'cd / && ids=$(XDG_RUNTIME_DIR=/run/user/$(id -u) podman ps -aq) || exit 9; test -z \"$ids\" && echo NONE'")
check(rc == 0 and out == "NONE", f"no containers are left in the VM (rc {rc}: {out[:100]})")
rc, out = maint("sudo -l -U runner | tail -1; stat -c '%U %a' /etc/ssh/authorized_keys.d /etc/ssh/authorized_keys.d/runner /opt/sandbox /opt/sandbox/vm_run.py; test -e /etc/cloud/cloud-init.disabled && echo CLOUDOFF; lsblk -no LABEL | grep -qi cidata && echo SEEDDISK; echo done")
check(rc == 0 and "not allowed" in out and out.split("\n")[1:] == ["root 755", "root 644", "root 755", "root 755", "CLOUDOFF", "done"], f"runner can't become root or change its own rules, cloud-init is off and the setup disk is gone ({out[:300]})")


# ───────────── the VM itself, if a job ever got out of its container ─────────────

def ps(script):
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference='Stop'; " + script], capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(r.stderr[-300:])
    return r.stdout.strip()


print("the firewall and the private network")
NIC = "vEthernet (AgentSandbox)"
facts = json.loads(ps("""$o = foreach ($n in 'AgentSandbox-Block-In','AgentSandbox-Block-Out-TCP','AgentSandbox-Block-Out-UDP','AgentSandbox-Block-Out-ICMPv4') {
  $r = Get-NetFirewallRule -Name $n -PolicyStore ActiveStore; $p = $r | Get-NetFirewallPortFilter; $a = $r | Get-NetFirewallAddressFilter; $i = $r | Get-NetFirewallInterfaceFilter; $app = $r | Get-NetFirewallApplicationFilter
  "$n|$($r.Enabled)|$($r.Direction)|$($r.Action)|$($r.Profile)|$($i.InterfaceAlias)|$($p.Protocol)|$(@($p.LocalPort) -join '+')|$(@($p.RemotePort) -join '+')|$($a.LocalAddress)|$($a.RemoteAddress)|$($app.Program)" }
ConvertTo-Json @($o)"""))
want = [f"AgentSandbox-Block-In|True|Inbound|Block|Any|{NIC}|Any|Any|Any|Any|Any|Any", f"AgentSandbox-Block-Out-TCP|True|Outbound|Block|Any|{NIC}|TCP|Any|1-21+23-65535|Any|Any|Any",
        f"AgentSandbox-Block-Out-UDP|True|Outbound|Block|Any|{NIC}|UDP|Any|Any|Any|Any|Any", f"AgentSandbox-Block-Out-ICMPv4|True|Outbound|Block|Any|{NIC}|ICMPv4"]
check(facts[:3] == want[:3] and facts[3].startswith(want[3]), f"the four block rules are on, exactly as set ({[f for f, x in zip(facts, want) if not f.startswith(x)]})")
check(ps("@(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object { $_.Enabled -ne 'True' }).Count") == "0", "Windows Firewall is on for every network type")
sw = ps("$a = @(Get-VMNetworkAdapter -VMName AgentSandbox); \"$($a.Count) $($a[0].SwitchName) $((Get-VMSwitch AgentSandbox).SwitchType) $((Get-NetIPInterface -InterfaceAlias '" + NIC + "' -AddressFamily IPv4).Forwarding) $(@(Get-NetNat -ErrorAction SilentlyContinue | Where-Object { \\\"$($_.InternalIPInterfaceAddressPrefix)\\\".StartsWith('192.168.250.') }).Count)\"")
check(sw == "1 AgentSandbox Internal Disabled 0", f"one network card, on the internal switch, with no forwarding or shared internet ({sw})")
snap = ps("$s = Get-VMSnapshot -VMName AgentSandbox -Name clean; \"$(@(Get-VMNetworkAdapter -VMSnapshot $s).SwitchName) $(@(Get-VMHardDiskDrive -VMSnapshot $s).Count)\"")
check(snap == "AgentSandbox 1", f"so is the clean state it goes back to, with one disk ({snap})")

# Closed ports look just like blocked ones. So: real listeners here, a temporary rule that would let the VM in if the block
# rules weren't there, and checks from this PC that the listeners work. Everything temporary is removed at the end.
lan = ps("(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 | Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1 | ForEach-Object { \"$((Get-NetIPAddress -InterfaceIndex $_.ifIndex -AddressFamily IPv4 | Select-Object -First 1).IPAddress) $($_.NextHop)\" })").split()
check(len(lan) == 2, "this PC's own address and its router are known")
hits, socks, ports = [], [], {}
TEMP_RULE = "AgentSandbox-Test-Allow"


def listen(sock, label, tcp):
    while True:
        try:
            if tcp:
                c, addr = sock.accept(); c.close()
            else:
                _, addr = sock.recvfrom(100)
            hits.append((label, addr[0]))
        except OSError:
            return


try:
    for ip in (HOST, lan[0]):
        for tcp in (True, False):
            k = socket.socket(socket.AF_INET, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM); k.bind((ip, 0))
            if tcp: k.listen()
            label = f"{'tcp' if tcp else 'udp'} {ip}"; ports[label] = k.getsockname()[1]; socks.append(k)
            threading.Thread(target=listen, args=(k, label, tcp), daemon=True).start()
    allow = ",".join(str(x) for x in ports.values())
    ps(f"foreach ($p in 'TCP','UDP') {{ New-NetFirewallRule -Name \"{TEMP_RULE}-$p\" -DisplayName 'Agent sandbox test (temporary)' -Direction Inbound -InterfaceAlias '{NIC}' -Action Allow -Protocol $p -LocalPort {allow} | Out-Null }}")
    for label, port in ports.items():
        kind, ip = label.split()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM) as c:
            c.settimeout(5); c.connect((ip, port))
            if kind == "udp": c.send(b"x")
    time.sleep(1)
    check({h[0] for h in hits} == set(ports), f"control: this PC can reach all {len(ports)} of its own listeners")
    hits.clear()
    targets = " ".join(f"{k.split()[0]}/{k.split()[1]}/{v}" for k, v in ports.items()) + f" tcp/{lan[1]}/80 tcp/{lan[1]}/443 tcp/1.1.1.1/443 tcp/8.8.8.8/53"
    sweep = ("try() { timeout 3 bash -c \"exec 3<>/dev/$1/$2/$3 && echo x >&3\" 2>/dev/null; }; try tcp " + VM + " 22 && echo CONTROL; "
             "for t in " + targets + "; do set -- ${t//\\// }; if [ $1 = udp ]; then for i in 1 2 3; do try $1 $2 $3; done; elif try $1 $2 $3; then echo REACHED $t; fi; done; "
             "getent hosts example.com >/dev/null && echo REACHED dns; echo SWEPT")
    rc, out = maint("ip route | grep -q '^default' && echo HASDEFAULT; " + sweep, 120)
    time.sleep(1)
    check(rc == 0 and out.split() == ["CONTROL", "SWEPT"] and not hits, f"as it is, the VM reaches itself and nothing else ({out[:200]} {hits[:4]})")
    hits.clear()
    # what an attacker with full control of the VM would try next: sending everything through this PC
    rc, out = maint(f"sudo ip route add default via {HOST} && ip route | grep -q '^default' && echo ROUTED; " + sweep + "; sudo ip route del default; ip route | grep -q '^default' || echo REMOVED", 120)
    time.sleep(1)
    check(rc == 0 and out.split() == ["ROUTED", "CONTROL", "SWEPT", "REMOVED"] and not hits, f"nor with root in the VM and a route through this PC ({out[:200]} {hits[:4]})")
finally:
    for k in socks: k.close()
    left = ps(f"Get-NetFirewallRule -Name '{TEMP_RULE}-*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; @(Get-NetFirewallRule -Name '{TEMP_RULE}-*' -ErrorAction SilentlyContinue).Count")
    check(left == "0", "the temporary test rules are gone")
check(w.healthy(CFG) and ran(job("echo fine"), "fine"), "and the sandbox still works after all that")

print("\nall good" if ok else "\nFAILED: don't give any agent access"); sys.exit(0 if ok else 1)
