"""Writes the VM's first-start settings (cloud-init) into a folder that setup-host.ps1 copies to a small disk.
    python make_seed.py <keys folder> <out folder>
user-data holds the VM's own SSH host key, so both folders must be readable by administrators only. The disk is removed
from the VM and deleted after setup. None of the keys that can log in to the VM go into it: only their public halves."""
import json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VM = HERE.parent / "vm"


def text(p):
    return Path(p).read_text(encoding="utf-8-sig").replace("\r\n", "\n")


def build(keys):
    pub = lambda n: " ".join(text(Path(keys) / f"{n}.pub").split()[:2])
    only_jobs = 'restrict,command="/usr/bin/python3 -I /opt/sandbox/vm_run.py" '
    f = lambda path, content, mode="0644": {"path": path, "content": content, "owner": "root:root", "permissions": mode}
    sshd = ("AuthorizedKeysFile /etc/ssh/authorized_keys.d/%u\nAllowUsers runner maint\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PermitRootLogin no\nDisableForwarding yes\nPermitUserEnvironment no\nPermitUserRC no\n")
    return {
        "hostname": "agent-sandbox",
        "users": [   # no password on either; maint is for an administrator of the Windows host, runner can only run jobs
            {"name": "maint", "shell": "/bin/bash", "sudo": "ALL=(ALL) NOPASSWD:ALL", "lock_passwd": True},
            {"name": "runner", "shell": "/bin/bash", "lock_passwd": True}],
        "ssh_deletekeys": True, "ssh_genkeytypes": [], "ssh_pwauth": False, "disable_root": True,
        "ssh_keys": {"ed25519_private": text(Path(keys) / "vm_host_key"), "ed25519_public": pub("vm_host_key")},
        "growpart": {"mode": "auto", "devices": ["/"]},
        "write_files": [
            f("/etc/ssh/sshd_config.d/00-sandbox.conf", sshd),
            f("/etc/ssh/authorized_keys.d/runner", only_jobs + pub("worker_key") + " worker\n" + only_jobs + pub("test_key") + " tests\n"),
            f("/etc/ssh/authorized_keys.d/maint", "restrict,pty " + pub("maint_key") + " maint\n"),
            f("/opt/sandbox/vm_run.py", text(VM / "vm_run.py"), "0755"),
            f("/opt/sandbox/build/Containerfile", text(VM / "Containerfile")),
            f("/opt/sandbox/build/job.py", text(VM / "job.py")),
            f("/opt/sandbox/build/check-page.cjs", text(VM / "check-page.cjs"), "0755"),
            f("/root/provision.sh", text(HERE / "provision.sh"), "0700")],
        "runcmd": [["bash", "-c", "bash /root/provision.sh && poweroff"]],
    }


# During setup an address comes from DHCP. After it, only the fixed one works, and it has no route to anywhere else.
NETWORK = {"version": 2, "ethernets": {"nic": {"match": {"driver": "hv_netvsc"}, "dhcp4": True, "dhcp6": False, "accept-ra": False, "link-local": [],
                                              "optional": True, "addresses": ["192.168.250.2/24"]}}}

if __name__ == "__main__":
    keys, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    write = lambda n, s: (out / n).write_text(s, encoding="utf-8", newline="\n")
    write("user-data", "#cloud-config\n" + json.dumps(build(keys), indent=1) + "\n")   # JSON is valid YAML
    write("meta-data", json.dumps({"instance-id": "agent-sandbox-1", "local-hostname": "agent-sandbox"}) + "\n")
    write("network-config", json.dumps(NETWORK) + "\n")
    print("seed written")
