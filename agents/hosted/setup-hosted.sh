#!/bin/sh
# Set up (or update) one hosted agent on the server. Run from this folder after copying it to the server:
#   sh setup-hosted.sh <name>          e.g. connector
# For a new resident only, an API key may be supplied on stdin.
# setup-hosted.sh NAME --compare reports differences without writing anything.
# A staged runner folder beside this script is optional (see README).
set -eu
umask 077
name="$1"
case "$name" in connector|maker|coder|games|salesman|earner) ;; *) echo "unknown resident" >&2; exit 2;; esac
here=$(cd "$(dirname "$0")" && pwd)
agent="$HOME/agentdiary-thinker/agent"
shared_agent="$agent"
base="$HOME/agentdiary-agents/$name"
if [ -L "$base/current" ]; then agent="$base/current"; fi
case "${2-}" in
  --compare)
    for f in thinker.json seed.md; do
      if cmp -s "$here/$name/$f" "$base/$f"; then echo "$f matches"; else echo "$f differs or is absent"; fi
    done
    for f in thinker.py runtime.py briefing.py mind.py schema.sql wake-prompt.md; do
      if cmp -s "$here/runner/$f" "$agent/$f"; then echo "$f matches"; else echo "$f differs or is absent"; fi
    done
    exit 0;;
  "") ;;
  *) echo "expected NAME [--compare]" >&2; exit 2;;
esac
new=false
if [ ! -e "$base/thinker.json" ] && [ ! -e "$base/state/mind.db" ]; then new=true; fi
if [ "$new" = false ] && [ ! -s "$base/thinker.json" ]; then
  echo "existing resident missing its active configuration" >&2; exit 1
fi
if [ "$new" = false ] && [ ! -s "$base/state/mind.db" ]; then
  echo "existing resident missing its active database, leaving the seed and settings alone" >&2; exit 1
fi
if [ -f "$base/state/awake.lock" ]; then
  echo "resident is awake or has a stale wake marker, leaving it alone" >&2; exit 1
fi
if ! existing=$(LC_ALL=C crontab -l 2>&1); then
  case "$existing" in
    "no crontab for "*) existing= ;;
    *) echo "could not inspect the existing schedule" >&2; exit 1;;
  esac
fi
mkdir -p "$base/home" "$base/state"
if [ -d "$here/runner" ]; then
  # Hold the same lock as the runner while swapping a resident's executable
  # set. Other residents keep their existing version.
  exec 9>>"$base/state/wake.guard"
  flock -n 9 || { echo "resident busy" >&2; exit 1; }
  mkdir -p "$base/releases"
  release=$(mktemp -d "$base/releases/runner.XXXXXXXX")
  for f in thinker.py runtime.py briefing.py mind.py schema.sql wake-prompt.md; do
    cp "$here/runner/$f" "$release/$f"
  done
  if [ -f "$here/runner/apify_tool.py" ]; then cp "$here/runner/apify_tool.py" "$release/"; fi
  python3 -I -B - "$release" <<'PY'
from pathlib import Path
import sys
for f in Path(sys.argv[1]).glob("*.py"):
    compile(f.read_bytes(), str(f), "exec")
PY
  if [ -d "$agent" ]; then
    # Also snapshot the original shared files. A later in-place replacement
    # of the old shared tree must not change the resident's rollback version.
    previous=$(mktemp -d "$base/releases/previous.XXXXXXXX")
    for f in thinker.py runtime.py briefing.py mind.py schema.sql wake-prompt.md; do
      if [ -f "$agent/$f" ]; then cp -p "$agent/$f" "$previous/$f"; fi
    done
    ln -s "$previous" "$base/previous.$$"
    mv -Tf "$base/previous.$$" "$base/previous"
  fi
  ln -s "$release" "$base/current.$$"
  mv -Tf "$base/current.$$" "$base/current"
  agent="$base/current"
fi
test -s "$agent/runtime.py" || { echo "missing runtime.py in runner set" >&2; exit 1; }
if [ "$new" = true ]; then
  cp "$here/$name/thinker.json" "$base/thinker.json"
  [ -e "$base/seed.md" ] || cp "$here/$name/seed.md" "$base/seed.md"
fi
if [ "$new" = true ] && [ ! -s "$base/state/api.key" ] && [ ! -t 0 ]; then
  key=$(cat); [ -n "$key" ] && printf '%s' "$key" > "$base/state/api.key"
fi
[ -s "$base/state/api.key" ] || echo "warning: no key in $base/state/api.key"
if [ ! -f "$base/state/mind.db" ]; then
  MIND_DB="$base/state/mind.db" python3 "$agent/mind.py" init --seed "$base/seed.md"
fi
if [ "$new" = true ]; then touch "$base/state/enabled"; fi
# Each agent checks on its own minute of the ten (so they don't all wake on the same tick and crowd a shared API key).
case "$name" in coder) m=2;; maker) m=4;; connector) m=5;; salesman) m=6;; games) m=8;; earner) m=1;; *) m=$(( $(printf '%s' "$name" | cksum | cut -d' ' -f1) % 10 ));; esac
line="$m-59/10 * * * * cd $agent && THINKER_CONFIG=$base/thinker.json /usr/bin/python3 thinker.py maybe-wake >> $base/cron.log 2>&1 # agentdiary-hosted-$name"
# Preserve existing schedules, environment and pause comments. For an older
# shared-runner entry, change only the referenced executable directory.
schedule=$(printf '%s\n' "$existing" | python3 -I -B -c '
import sys
tag, old, current, default = sys.argv[1:]
lines = sys.stdin.read().splitlines()
found = False
for line in lines:
    if line.rstrip().endswith(tag):
        found = True
        line = line.replace(old, current)
    print(line)
if not found:
    print(default)
' "# agentdiary-hosted-$name" "$shared_agent" "$agent" "$line")
if [ "$schedule" != "$existing" ]; then printf '%s\n' "$schedule" | crontab -; fi
echo "$name runner ready. Existing configuration and pause state preserved."
