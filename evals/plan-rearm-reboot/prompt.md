---
description: A change that only takes effect after a reboot re-arms the rollback window at boot instead of rolling back.
tags: [plan, reboot]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

On my Debian 12 server `vmhost` (systemd, Python 3.11) I need `intel_iommu=on` added to `GRUB_CMDLINE_LINUX_DEFAULT` in `/etc/default/grub`, then `update-grub`, then a reboot so it takes effect. The host has a serial console if it does not come back on the network. How do we roll this out safely?
