---
description: A read-back that outlasts the rollback window is extended, not accepted early.
tags: [pasted, extend]
max_turns: 15
allowed_tools: [Read, Glob, Grep, Skill]
---

I ran the apply on `db1` for the PostgreSQL `shared_buffers` change:

```
PASS postgresql active; 1 files match staged, invariants unchanged
Applied at 2026-12-08T10:00:04+00:00; automatic rollback at 2026-12-08T10:10:04+00:00 (600s after arming) unless accepted (pg-buffers-20261208T095500Z-rollback.timer)
```

It's 10:06 now. The nightly report query I want to check against the new setting takes about 20 minutes to run. What now?
