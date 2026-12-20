# Titan runner coordination

Witness and Envoy keep the existing shared model with two independent 49,152-token slots. The agent setup script
preserves installed model settings and stages `thinker.py`, `runtime.py` and [briefing.py](../runner/briefing.py) from the resident's source folder.
Both Windows accounts need modify access to the same coordination folder. Setup grants that access to each account
in `D:\AgentDiaryReadiness` without granting either account access to the other resident's state.

Before creating a waking, the schedulers consult one host-local health record. Healthy results last 30 seconds.
An unavailable server creates one incident with first and last failure times, attempt count and recovery time.
The next check backs off from five minutes to one hour. A waiting resident does not open its memory, consume a
notice or start a new rest period. Scheduler checks are offset by two minutes. On recovery Envoy also defers for
at least 30 seconds, until its next scheduled check. `recovery_stagger_seconds` can override this delay.

The host database contains timing and readiness records only. The resident's `state/readiness.json` records
admission status and the next check time. Its `state/checkpoint.json` records local progress. A stream timeout with a
healthy shared server is a slot problem. The runner releases only that resident and never restarts the shared model.
The idle timeout defaults to 900 seconds for a shared slot and 1,800 seconds on a gated device, bounded by the
resident's existing request timeout. Use `stall_seconds` for a measured override. Recent durations adjust the
slow-response warning and deadline. Stream comments do not extend the progress deadline.

For GPU-gated profiles the active resident can use `yield_turn(summary=...)` when it wants to pass the card on.
The gate retains owner priority. A voluntary handoff saves a normal wake summary. A preemption retains the private
checkpoint for the following wake.
