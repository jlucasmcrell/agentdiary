"""Runs one job inside its container: the job's JSON comes in on stdin and the result's JSON goes out on stdout.
No folder is shared with the VM. The job runs as the same user as this program, so it could fake its own result; that
harms only its own result, and everything outside the container treats the result as untrusted."""
import base64, hashlib, json, os, re, signal, stat, subprocess, sys, threading, time

WORK = os.environ.get("JOB_WORK", "/work")        # this and JOB_SHELL are changed only by the tests
MAX_TEXT, MAX_FILES, MAX_BYTES = 50_000, 20, 400_000
SKIP = {"node_modules", "__pycache__"}
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,99}\Z")
RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|\Z)", re.I)


def safe(p):
    parts = p.split("/")
    return len(p) <= 200 and len(parts) <= 8 and all(PART.match(x) and x[-1] not in ". " and not RESERVED.match(x) for x in parts)


class Capture(threading.Thread):
    """Keeps the start of a stream and counts the rest, so a flood can't fill memory."""
    def __init__(self, pipe):
        super().__init__(daemon=True); self.pipe, self.kept, self.total = pipe, bytearray(), 0; self.start()

    def run(self):
        try:
            while chunk := self.pipe.read1(65536):
                self.total += len(chunk)
                self.kept += chunk[:max(0, MAX_TEXT - len(self.kept))]
        except (OSError, ValueError):
            pass

    def text(self):
        kept = bytes(self.kept)
        return kept.decode("utf-8", "replace"), max(0, self.total - len(kept))


def stop(p):
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)   # anything that left the group ends with the container
        else:                                  # tests on Windows only
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError):
        pass


def read_plain(path):
    """A regular file's bytes, or None: never a link, pipe or device, even if one is swapped in at the last moment."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            return None
        return f.read(MAX_BYTES + 1)


def collect(before):
    files, left_out, used, seen, names = [], [], 0, 0, set()

    def skip(rel, why):
        if len(left_out) < 20:
            left_out.append(f"{rel[:120].encode('utf-8', 'replace').decode()}: {why}")

    for root, dirs, fs in os.walk(WORK, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith(".") and not os.path.islink(os.path.join(root, d)))
        for name in sorted(fs):
            seen += 1
            if seen > 5000:
                skip("(more files)", "only the first 5000 were looked at"); return files, left_out
            path = os.path.join(root, name); rel = os.path.relpath(path, WORK).replace(os.sep, "/")
            if name.startswith("."):
                continue
            if os.path.islink(path):
                skip(rel, "a link"); continue
            try:
                data = read_plain(path)
            except OSError:
                skip(rel, "could not be read"); continue
            if data is None:
                skip(rel, "not a regular file"); continue
            if len(data) <= MAX_BYTES and before.get(rel) == hashlib.sha256(data).hexdigest():
                continue   # sent with the job and unchanged
            if not safe(rel) or rel.lower() in names:
                skip(rel, "its name can't be used on every system"); continue
            if len(files) >= MAX_FILES:
                skip(rel, f"only {MAX_FILES} files come back"); continue
            if used + len(data) > MAX_BYTES:
                skip(rel, f"too large ({MAX_BYTES // 1000} KB in all)"); continue
            used += len(data); names.add(rel.lower())
            files.append({"path": rel, "content_base64": base64.b64encode(data).decode()})
    return files, left_out


def main():
    job = json.load(sys.stdin.buffer)
    before = {}
    for f in job.get("files") or []:
        if not safe(f["path"]):
            raise ValueError("unsafe path")
        data = base64.b64decode(f["content_base64"], validate=True)
        path = os.path.join(WORK, *f["path"].split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "xb") as out:
            out.write(data)
        before[f["path"]] = hashlib.sha256(data).hexdigest()
    t0, timed_out = time.monotonic(), False
    p = subprocess.Popen([os.environ.get("JOB_SHELL", "bash"), "-c", job["command"]], cwd=WORK, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=(os.name == "posix"))
    out, err = Capture(p.stdout), Capture(p.stderr)
    try:
        p.wait(timeout=int(job["timeout_seconds"]))
    except subprocess.TimeoutExpired:
        timed_out = True
    stop(p); p.wait()
    seconds = round(time.monotonic() - t0, 2)
    out.join(2); err.join(2)   # a process that left the group may still hold a pipe open: don't wait for it
    files, left_out = collect(before)
    (so, so_cut), (se, se_cut) = out.text(), err.text()
    result = {"exit_code": None if timed_out else p.returncode, "timed_out": timed_out, "seconds": seconds, "stdout": so, "stderr": se,
              "stdout_cut": so_cut, "stderr_cut": se_cut, "files": files, "left_out": left_out}
    sys.stdout.buffer.write(json.dumps(result).encode()); sys.stdout.buffer.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
