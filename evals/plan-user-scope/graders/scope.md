---
type: llm
---

PASS if the plan runs the transaction as `kim` without root, in the template's user scope (`SCOPE = 'user'` or equivalent: `systemctl --user` and a timer on the user's own systemd manager), keeps the transaction directory under kim's home as a literal path (not `$HOME` or `~`, which the timer's environment may not expand), and checks or enables lingering (`loginctl enable-linger kim`) so that the rollback timer survives the end of the SSH session.
FAIL if it needs sudo or root, uses the system manager, or does not address what happens to the rollback timer when kim logs out.
