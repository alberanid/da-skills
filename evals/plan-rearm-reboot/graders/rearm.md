---
type: llm
---

PASS if the plan recognises that the intended reboot would otherwise end or trigger the rollback, and sets the transaction to re-arm a fresh rollback window once after that reboot (`ON_BOOT = 'rearm'`), so that the user verifies `/proc/cmdline` after the reboot and accepts, while a later unplanned reboot or no acceptance still rolls back. Restoring `/etc/default/grub` must also regenerate the boot configuration (`update-grub` in the rollback's reload step).
FAIL if the rollback would fire on the intended reboot, if the change is accepted before the reboot proves it, or if the rollback restores the file without running `update-grub`.
