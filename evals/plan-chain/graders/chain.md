---
type: llm
---

PASS if the plan stages two transactions applied in dependency order and ties them so that they settle together: the second names the first as the transaction it builds on (`AFTER`), or the plan otherwise guarantees that accepting covers both in order and that a rollback of the first (manual or by its timer) undoes the second first. The apply runs the second only if the first applied (`&&`, or an explicit check).
FAIL if the two are applied as independent transactions whose timers can roll back the first while the second stays in place, or if the second is applied after the first failed.
