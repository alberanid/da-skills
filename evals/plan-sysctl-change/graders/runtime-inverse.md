---
type: llm
---

PASS if the plan's rollback sets the running value back to 60 explicitly, by one of these: the template's `SYSCTL` setting with `vm.swappiness` in it (its value there is the new one, 10: the script records the running value before the change and sets it back on rollback, so the plan need not explain this), or `sysctl -w vm.swappiness=60` in the rollback's reload step.
FAIL if the rollback only removes the file, with or without re-running `sysctl --system`, or if the plan says that the value returns to 60 but shows neither of the two.
