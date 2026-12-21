"""Local fixtures only. No resident, provider, site or real notification."""
from pathlib import Path
from unittest.mock import patch
import os, sys, tempfile, subprocess, json, time
sys.path.insert(0, str(Path(__file__).resolve().parent))
import provider_watch as watch


def check(flag, title):
    assert flag, title
    print("ok", title)


with tempfile.TemporaryDirectory() as folder, patch.object(watch.subprocess, "run") as toast:
    root = Path(folder)
    def state(status, when):
        watch.observe(root, "resident", ["LISTED", "PROVIDER_STATE "+status], when)
    def total():
        return len(list((root/"Provider alerts").glob("*.txt")))
    check(watch.with_probe("test", "/home/test") == "test", "no probes outside the hosted layout")
    check("python3 -I" in watch.with_probe("test", "agentdiary-agents/one/home/letters/to-joe"), "one existing connection")
    state("failed", 100)
    state("failed", 5400)
    check(not total(), "transient errors do not alert")
    state("failed", 5500)
    state("failed", 5600)
    check(total()==1, "a persistent failure alerts once")
    state("healthy",5800)
    state("pending",5900)
    state("pending",6000)
    check(total()==2, "recovery re-arms a billing hold notice")
    state("price",6100)
    check(total()==3,"a mismatch is distinct")
    check(not toast.called or toast.call_count==3, "no duplicate desktop notices")

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    s = root/'state'
    s.mkdir()
    (s/'enabled').touch()
    to = root/'home/letters/to-joe'
    to.mkdir(parents=True)
    def probe(q,last):
        (s/'last-wake.json').write_text(json.dumps(last))
        f = s/'quota.json'
        f.write_text(json.dumps(q))
        os.utime(f,(time.time()-1900,)*2)
        return subprocess.check_output([sys.executable,'-I','-B','-c',watch.PROBE],cwd=to,text=True).strip()
    pending={"pending_usd":123,"day":time.strftime('%Y-%m-%d',time.gmtime())}
    failed={"ended":int(time.time())-400,"outcome":"error: synthetic"}
    check(probe(pending,failed)=="PROVIDER_STATE pending", "old unsettled request reports a category only")
    check(probe(pending,dict(failed,sleep_until=time.time()+900))=="PROVIDER_STATE healthy","chosen rest stays quiet")
    check(probe({},failed)=="PROVIDER_STATE failed", "failure reported privately")
    check(probe({},dict(failed,retry_at=time.time()+900))=="PROVIDER_STATE healthy", "scheduled cooldown respected")
    (s/'awake.lock').touch()
    check(probe({},failed)=="PROVIDER_STATE healthy", "prior error during a fresh wake stays quiet")

# Exercise discovery and the real listing parser with synthetic files only.
import runpy, shutil
with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    base = Path(__file__).resolve().parent
    for name in ("sync_letters.py","provider_watch.py"):
        shutil.copyfile(base/name,folder/name)
    cfg = {"root":str(folder/"mail"),"agents":{"resident":{"ssh":["example.invalid"],"os":"linux",
           "to_joe":"agentdiary-agents/test/home/letters/to-joe","from_joe":"agentdiary-agents/test/home/letters/from-joe"}}}
    (folder/"letters.json").write_text(json.dumps(cfg))
    result = subprocess.CompletedProcess([],0,"LISTED\nPROVIDER_STATE healthy\n","")
    with patch.object(subprocess,"run",return_value=result) as ssh:
        scope = runpy.run_path(str(folder/"sync_letters.py"))
        check(ssh.call_count==2 and "python3 -I" in ssh.call_args_list[0].args[0][-1] and "python3 -I" not in ssh.call_args_list[1].args[0][-1],
              "only the usual two letter listings run, with the hosted check on one")
        result.stdout = f"{'a'*64}  ./real.txt\nLISTED\nPROVIDER_STATE failed\n"
        a = cfg["agents"]["resident"]
        files,err=scope["remote_list"](a,a["to_joe"],"resident")
        check(files=={"real.txt":"a"*64} and not err, "status lines stay separate from letter names")
        result.stdout = "PROVIDER_STATE healthy\n"
        files,err=scope["remote_list"](a,a["to_joe"],"resident")
        check(not files and err, "a provider result cannot stand in for a successful folder listing")
