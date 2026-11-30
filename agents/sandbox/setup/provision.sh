#!/bin/bash
# Runs once as root, on the VM's first start, while it still has internet. It turns the VM off only if everything worked;
# otherwise the VM stays on and /var/log/cloud-init-output.log says why.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
# The network may not be up yet (nothing waits for it, so that a start without it is quick later on).
for _ in $(seq 60); do getent hosts deb.debian.org >/dev/null && break; sleep 5; done
for i in 1 2 3 4 5; do apt-get -o APT::Update::Error-Mode=any update && break; [ "$i" -lt 5 ]; sleep 15; done
apt-get -y upgrade
apt-get install -y --no-install-recommends podman crun uidmap dbus-user-session fuse-overlayfs netavark aardvark-dns passt python3 ca-certificates

# "runner" runs the containers without root. It needs its own id ranges, and permission to set limits on them.
id -nG runner | grep -qwE 'sudo|adm|root' && { echo "runner is in a privileged group"; exit 1; }
grep -q '^runner:' /etc/subuid || usermod --add-subuids 200000-265535 runner
grep -q '^runner:' /etc/subgid || usermod --add-subgids 200000-265535 runner
mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
systemctl daemon-reload
loginctl enable-linger runner
uid=$(id -u runner)
systemctl restart "user@$uid.service"
for _ in $(seq 30); do [ -S "/run/user/$uid/bus" ] && break; sleep 1; done
[ -S "/run/user/$uid/bus" ]

chown -R root:root /opt/sandbox && chmod 0755 /opt/sandbox /opt/sandbox/vm_run.py
as_runner() { (cd /home/runner && runuser -u runner -- env HOME=/home/runner XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"); }
as_runner podman build --pull=always -t localhost/agent-sandbox:current /opt/sandbox/build
as_runner podman image exists localhost/agent-sandbox:current

# The limits have to be real, so check from inside a container before calling this done.
limits=$(as_runner podman run --rm --network=none --memory=2g --memory-swap=2g --cpus=2 --pids-limit=256 localhost/agent-sandbox:current \
  cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max /sys/fs/cgroup/cpu.max)
[ "$(echo $limits)" = "2147483648 256 200000 100000" ]

# SSH: keys only, read from a place runner can't change, and no forwarding. sshd checks its settings before using them.
sshd -t
systemctl restart ssh
# Nothing here should try to reach the internet once the VM is cut off from it.
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
# cloud-init has done its one job. Off, it can't change keys or the network at a later start.
touch /etc/cloud/cloud-init.disabled
touch /var/lib/sandbox-ready
