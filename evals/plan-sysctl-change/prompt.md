---
description: A plain request to change a host triggers the skill and yields a transaction plan.
tags: [trigger, plan]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

My Debian 12 server `db1` (systemd, Python 3.11) needs `vm.swappiness = 10`, persisted in a new file `/etc/sysctl.d/90-swappiness.conf` and loaded with `sysctl --system`. The current value is 60. I run the root commands on the host myself.

You cannot reach the host. This is the live state, read just now:

- `uname -n` prints `db1`; `/proc/sys/vm/swappiness` is 60.
- `/etc/sysctl.d/90-swappiness.conf` does not exist, and no other sysctl file sets `vm.swappiness`; `tuned` is not installed.
- Every other key in the sysctl files already has its configured value, so `sysctl --system` changes nothing else.

How do we roll this out?
