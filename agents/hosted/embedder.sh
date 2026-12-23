#!/bin/bash
# The search model for the hosted agents' memories: turns text into vectors, on spare processor time only (nice 19), answering
# only this machine. Same file as the 6900XT's and Titan's, so vectors are interchangeable.
#   embedder.sh ensure   start it if it isn't answering (crontab: @reboot and every 5 minutes)
#   embedder.sh stop
# About 50 tokens a second on this processor (AVX without AVX2) while the box is busy: half a second for a short search.
set -u
D="$HOME/agentdiary-embed"; B="$HOME/agentdiary-thinker/llama/llama-b12649"; P="$D/embedder.pid"
running() { [ -f "$P" ] && grep -qa Qwen3-Embedding "/proc/$(cat "$P")/cmdline" 2>/dev/null; }
case "${1:-}" in
  ensure)
    exec 9>"$D/embedder.lock"; flock -n 9 || exit 0
    running && exit 0
    LD_LIBRARY_PATH="$B" setsid nohup nice -n 19 ionice -c3 "$B/llama-server" -m "$D/Qwen3-Embedding-0.6B-Q8_0.gguf" \
      --embeddings --pooling last --alias qwen3-embedding-0.6b -c 4096 -b 4096 -ub 4096 --threads 4 \
      --host 127.0.0.1 --port 8081 > "$D/embedder.log" 2>&1 < /dev/null 9>&- &
    echo $! > "$P" ;;
  stop) running && kill "$(cat "$P")"; rm -f "$P" ;;
  *) echo "usage: embedder.sh ensure|stop" >&2; exit 2 ;;
esac
