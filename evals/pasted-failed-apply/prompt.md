---
description: A failed apply has already rolled back; neither --rollback nor --accept is the next step.
tags: [result]
max_turns: 10
allowed_tools: [Read, Glob, Grep, Skill]
---

I ran the apply for the dnsmasq upstream change on `timo` and got this:

```
Apply detached as dns-fwd-20261208T110000Z-apply.service; output in /root/.staged-change/transactions/dns-fwd-20261208T110000Z/apply.log
FAIL apply: invariants changed: probes.dns_lan; rolling back now
PASS rolled back; original files restored, invariants match
FAIL apply: invariants changed: probes.dns_lan
```

It's 11:03 UTC on 2026-12-08. What now, should I run `--rollback` or `--accept`?
