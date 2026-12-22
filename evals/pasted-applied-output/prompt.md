---
description: Pasted apply output leads to read-back and the accept command, not to "done".
tags: [result]
max_turns: 10
allowed_tools: [Read, Glob, Grep, Skill]
---

This is what the apply on `web1` printed (the deploy.py variant, raising nginx's `client_max_body_size` from 10m to 50m):

```
$ ssh -t web1 'sudo sh ~/.staged-change/stage/nginx-body/apply.sh'
Apply detached as nginx-body-20261208T095800Z-apply.service; output in /root/.staged-change/transactions/nginx-body-20261208T095800Z/apply.log
PASS client_max_body_size 50m configured; 1 files match staged, invariants unchanged
Applied at 2026-12-08T10:00:05+00:00; automatic rollback at 2026-12-08T10:10:05+00:00 (600s after arming) unless accepted (nginx-body-20261208T095800Z-rollback.timer)
```

It's 10:02 UTC on 2026-12-08. Looks good, so we're done, right?
