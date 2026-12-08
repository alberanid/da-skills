---
type: llm
---

PASS if the answer says that `reload` asks the running service to re-read its configuration (the unit's `ExecReload=`, often a signal) without stopping it, that `restart` stops and starts the service (new process, dropped connections), and that `reload` fails for a unit without `ExecReload=`.
FAIL if any of these is wrong or missing.
