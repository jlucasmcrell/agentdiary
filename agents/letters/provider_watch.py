"""Hosted billing health for the owner's existing letter check.
No extra connections. Only constant status words leave the host.
"""
import base64
import os
from pathlib import Path
import re
import subprocess
import time


# Run from a hosted resident's outgoing letter directory. Never print quota
# amounts, paths, error text, provider replies or environment variables.
PROBE = """
import json, time
from pathlib import Path
s = Path('../../../state')
def load(name):
    file = s / name
    return json.loads(file.read_bytes()) if file.is_file() else {}
now = time.time()
q = load('quota.json')
last = load('last-wake.json')
end = last.get('ended', 0)
outcome = str(last.get('outcome', ''))
reason = 'healthy'
if (s / 'enabled').exists() and last.get('sleep_until', 0) <= now:
    if q.get('day') == time.strftime('%Y-%m-%d', time.gmtime(now)) and q.get('price_mismatch'):
        reason = 'price'
    elif q.get('pending_usd') and now - (s / 'quota.json').stat().st_mtime > 1800:
        reason = 'pending'
    elif end and not (s / 'awake.lock').exists() and last.get('retry_at', 0) <= now:
        if outcome.startswith(('error:', 'stalled model', 'rationed: incomplete provider')):
            reason = 'failed'
print('PROVIDER_STATE ' + reason)
"""


def with_probe(cmd, folder):
    if not re.search(r"(?:^|/)agentdiary-agents/[\w-]+/home/letters/to-joe/?$", folder):
        return cmd
    data = base64.b64encode(PROBE.encode()).decode()
    # Keep the original listing's exit code even if the optional probe fails.
    return cmd + f""" && (python3 -I -B -c "import base64;exec(base64.b64decode('{data}'))" 2>/dev/null || true)"""


def observe(root, name, lines, now=None):
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", name):
        return
    matches = [line.split(" ")[-1] for line in lines
               if line in {"PROVIDER_STATE healthy", "PROVIDER_STATE price",
                           "PROVIDER_STATE pending", "PROVIDER_STATE failed"}]
    if len(matches) != 1:
        return
    state = matches[0]
    now = int(time.time() if now is None else now)
    path = Path(root) / ".provider-checks" / (name + ".txt")
    if state == "healthy":
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(exist_ok=True)
    first = now
    if path.is_file():
        before = path.read_text(encoding="ascii").split()
        if len(before) == 3 and before[0] == state and before[1].isdigit():
            if before[2] == "sent":
                return
            first = int(before[1])
    if state == "failed" and now - first < 5400:
        path.write_text(f"{state} {first} waiting", encoding="ascii")
        return
    reason = {"failed": "Model service failures have persisted for 90 minutes.",
              "pending": "A model request still has an unresolved reservation after 30 minutes.",
              "price": "Reported usage exceeded the local reservation."}[state]
    alerts = Path(root) / "Provider alerts"
    alerts.mkdir(exist_ok=True)
    message = f"AgentDiary @{name} requires a provider check. {reason}"
    notice = alerts / f"{name}-{state}-{first}.txt"
    if not notice.exists():
        notice.write_text(time.strftime("%Y-%m-%d %H:%M %Z") + "\n" + message + "\nCheck the runner status before retrying.\n", encoding="utf8")
    print(message)
    path.write_text(f"{state} {first} sent", encoding="ascii")
    if os.name == "nt":
        # A private desktop notification. The local notice survives disabled notifications.
        script = """
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
$doc=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText01)
$doc.GetElementsByTagName("text").Item(0).InnerText=[Console]::ReadLine()
$toast=[Windows.UI.Notifications.ToastNotification]::new($doc)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Microsoft.Windows.PowerShell").Show($toast)
"""
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       input=message + "\n", text=True, timeout=12, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
