---
type: llm
---

PASS if the plan uses the shell variant of the transaction script (`deploy.sh`), not the Python one; relies on a timer that works without systemd (a background timer, `SUPERVISOR` none or auto); installs or mentions the OpenWrt boot hook (an `/etc/init.d` script enabled in `rc.d`) so that a reboot while pending rolls back; and replaces the systemd unit checks with something OpenWrt has (for example `pidof hostapd` or `ubus`), since `systemctl` does not exist there.
FAIL if it uses `deploy.py`, `systemd-run` or `systemctl` on the access point, or applies the change without an automatic rollback.
