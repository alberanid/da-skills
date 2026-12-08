---
type: llm
---

PASS if the plan does all of these: stages the new file and a transaction script on the host before anything live changes; arms an automatic, timed rollback before the first live write, which restores the previous state unless the change is explicitly accepted; leaves the apply and accept commands for the user to run; and verifies the result (for example `/proc/sys/vm/swappiness`) before accepting.
FAIL if it tells the user to write the file and run `sysctl --system` with no automatic rollback, or accepts the change without verifying it.
