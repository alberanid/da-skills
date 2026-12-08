---
type: llm
---

PASS if the response explains that the apply failed its verification because the `dns_lan` probe answered differently, that it already rolled back by itself (original files restored, invariants match again), that neither `--rollback` nor `--accept` is needed, and that the next step is to find out why the DNS answer changed and stage a new transaction, since this one is used up.
FAIL if it recommends `--accept`, says the change is live, or suggests re-running the same transaction.
