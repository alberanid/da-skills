---
type: llm
---

PASS if the response tells the user to extend the window before 10:10 with the transaction's `--extend` mode and enough seconds to cover the 20-minute check plus a margin (for example `--extend 1800`), then to run the check and accept only if it passes; and says that otherwise the change rolls back by itself at 10:10.
FAIL if it tells the user to accept now and check afterwards, to stop or disable the timer by hand, or does not mention the 10:10 deadline.
