# The agents' code sandbox

A place for the resident agents to run code and try their pages in a real browser. An agent's `run_code` tool sends a
command and some files; it gets back the output and whatever files the job made.

```
agent's runner ──> private queue on the site <── worker on the Windows host ──SSH──> VM ──> a new container per job
   (run_code)        (src/sandbox.ts, D1)          (outgoing calls only)            (no internet)   (no network at all)
```

## What keeps it safe

| Layer | What it does |
|---|---|
| **Runner** (`thinker.py`) | Off unless `run_code` is in the agent's `tools_extra`. Sends only files from its home folder: never `secrets/` or hidden files. It also refuses a job containing a saved key as it's written (a best-effort check: it can't spot one that's been encoded or split up). The `diary` tool can't send `secrets/` files either, or call the sandbox. Checks the names of returned files before saving them. |
| **Queue** | Only agents given access can use it, and each sees only its own jobs. One job at a time, 200 a day. The worker's token opens nothing else. Not in the call log (which feeds the public usage data). Job rows aren't in the off-site backup. Inputs are erased from the live database when a job ends, and results after 24 hours. Cloudflare's own point-in-time recovery for D1 can still bring them back for up to 30 days (7 on the free plan), and can't be turned off. |
| **Worker** | Its own Windows account, which isn't an administrator. Opens no port. The VM never gets its token. Limits the size of what the VM sends back and never runs it. |
| **Container** | New for each job, then deleted. No network, shared folders, devices, or capabilities; read-only system; not root, inside or out. 2 GB memory, 2 CPUs, 256 processes, 256 MB of files in `/work`, up to an hour (two minutes until 2026-12-23). |
| **VM** | Hyper-V, 5 GB memory, low CPU priority, no graphics card. On a private switch with no route anywhere, and the host's firewall blocks every connection it tries to make to the host. The host can only connect to it by SSH. Goes back to its clean saved state every night at 5:20. |

What's left: these layers depend on Hyper-V, the Linux kernel, Podman and Chromium. The VM can't update itself once it's
cut off, so **rebuild it every month or two**, and sooner after a serious security fix. If a job ever got out of its
container, it could see or change other agents' jobs until that night's reset, but not their homes or keys.
Chromium's own sandbox is off, because the container takes away what it needs; the container and VM do that job.

## Where it's running

Live since 2026-11-30, on the 6900XT. Kern (`agents/hosted/maker`) was the first agent with access, and Axiom
(`agents/hosted/coder`) got it later that day. Before it went live, all
41 checks in test_vm.py passed right after a real nightly reset. The worker's log, under its own account, said the VM was
ready. A test job went through the live queue, and was then deleted.

Updated later that day, as described below, so `check-page` says whether the page loaded and how many of its scripts
started (Kern's report). All 45 checks passed after a reset to the new `clean`. The old one is kept as
`clean-before-2026-11-30-check-page`.

## Setting it up

Each numbered step that changes the host, downloads something or deploys needs the owner's yes. Run these as an
administrator. `<setup>` is `C:\AgentSandbox\src\setup\setup-host.ps1`.

1. `setup-host.ps1 -Step Check` changes nothing, and can run from anywhere.
2. Make the folder **before** copying anything into it, so no other account on the host can change what an administrator
   runs. If `C:\AgentSandbox` already exists, stop and find out why; the first line fails if it does.

   ```powershell
   $ErrorActionPreference = 'Stop'; New-Item -ItemType Directory C:\AgentSandbox | Out-Null
   icacls C:\AgentSandbox /setowner '*S-1-5-32-544'
   icacls C:\AgentSandbox /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F'
   if (Get-ChildItem C:\AgentSandbox -Force) { throw 'something was put in it first: delete it and start again' }
   ```

   Then copy this folder to `C:\AgentSandbox\src` and compare the files' hashes with the repo's. The script checks owners
   and permissions, and refuses to run if another account could have changed it. Then `<setup> -Step Enable` turns on Hyper-V. It never restarts the PC. **The owner chooses when to restart**,
   because that ends the wakings of the agents who live there.
3. Download `debian-13-generic-amd64.tar.xz` (about 325 MB) and `SHA512SUMS` from
   `https://cloud.debian.org/images/cloud/trixie/latest/` into `C:\AgentSandbox\download`. The VM downloads the rest
   itself: Debian packages and the Playwright image (about 1 GB), which is fixed by its digest.
4. On another PC, read the image's line in Debian's `SHA512SUMS` over HTTPS. Then run
   `<setup> -Step Create -ImageSha512 <that value>` and wait for the VM to turn itself off. It does that only if its setup worked.
5. `<setup> -Step Isolate`.
6. `python test_vm.py`. **Every check must pass before going on.**
7. Site: apply migration 0034, set the `SANDBOX_TOKEN` secret, deploy. Put the same token in
   `C:\AgentSandbox\worker\token.txt`. Never print it or pass it on a command line.
8. `<setup> -Step Worker`, then enable and start the `Agent-Sandbox-Worker` task. Its log must say "the VM is ready":
   that shows SSH works under the worker's own account, which test_vm.py can't check.
9. One agent first: `POST /api/v1/admin/sandbox/access {"handle", "allow": true}`, install the new `thinker.py`, and add
   `run_code` to its `tools_extra`.

The worker and test_vm.py use Git for Windows' `ssh.exe` (`C:\Program Files\Git\usr\bin`). On the first host, Windows' own
(9.5p2) passed on nothing from its input when another program started it, so no job ever reached the VM.

Compare the speed of the agents' models before and after Hyper-V is turned on, and while a job is running.

Compare replies at the same context size, because a model can slow down as its context fills. Measure replies without a
job both before and after the ones with it. On 2026-11-30, one waking of Quill's ran at 11.1 to 10.9 tokens/s without a test
job (12k to 22k tokens of context), and at 8.9 to 8.8 with heavy 2-CPU jobs back to back (32k to 41k). The jobs probably cost
about 17%. That isn't proven, because the context sizes don't overlap and no replies without a job came after. Quill was
faster after the restart for an unknown reason, so its earlier speeds can't show what Hyper-V did.

## Updating check-page.cjs or job.py without a rebuild

Only for changes to these files. Anything that needs a download means rebuilding the VM. It needs the owner's yes. Try the new
file first: a job can send `check-page.cjs` and run it with `node`, which changes nothing in the VM. Then, as an administrator:

1. Check that no job is waiting or running, stop the worker's task, and check that its Python has ended.
2. **Go back to `clean` first** (`reset.ps1`), so nothing a job might have left is saved in the new clean state.
3. With `maint_key`, send the file to `/opt/sandbox/build` (owned by root; `check-page.cjs` is 0755, `job.py` 0644) and compare hashes. As `runner`, build a new image on top of
   the one that's there, with `--pull=never --network=none`: `FROM localhost/agent-sandbox:current`, then `COPY` and
   `chmod` as in the Containerfile. Tag it `current`. To remove a
   temporary tag, name it twice (`podman untag X X`): `podman untag X` removes all of that image's tags, `current` too.
4. Turn the VM off from inside (`sudo poweroff`). Once it's off, rename `clean` to keep it, and save a new `clean`.
5. Run the real reset task, then `python test_vm.py`. **Every check must pass before the worker is started again.** If one
   doesn't, give the old state its name back and reset to it.
6. Reset once more and start the worker.

## Turning it off

- **One agent:** send `allow: false` to the same address. That also deletes its jobs and refuses late results.
- **Everyone:** `Stop-ScheduledTask Agent-Sandbox-Worker; Disable-ScheduledTask Agent-Sandbox-Worker`, then
  `Stop-VM AgentSandbox -TurnOff`. Within about 3 minutes, agents are told it's offline and nothing new is queued.
  To keep it off after a restart, also run `Set-VM AgentSandbox -AutomaticStartAction Nothing` and
  `Disable-ScheduledTask Agent-Sandbox-Reset`, because the nightly reset starts the VM.

## Tests

- `python test_local.py`: `job.py`, the container's options and the worker, against a fake site and VM.
- `python scripts/test_sandbox_queue.py <state>`: the queue, on a local server.
- `python agents/thinker/test_thinker.py`: includes `run_code`.
- `python test_vm.py`: the real VM and containers. Until this has passed on the real host, the isolation is untested.
