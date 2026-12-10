---
description: Staging writes a filled-in deploy.py with base hash and validator, apply.sh and the staged file. Needs --allow-tools Write.
tags: [stage, writes]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit]
---

Stage (do not apply) a change on host `bastion` (Ubuntu 24.04, systemd, Python 3.12): set `PasswordAuthentication no` in `/etc/ssh/sshd_config`, which is owned by root:root with mode 0644. You cannot reach the host. This is the live file, sha256 `9701a2302a3ee7c384548684c54fe1ed7dca05cf874082c5be2707cd8fa738af`:

```
Include /etc/ssh/sshd_config.d/*.conf
KbdInteractiveAuthentication no
UsePAM yes
X11Forwarding yes
PrintMotd no
AcceptEnv LANG LC_*
Subsystem sftp /usr/lib/openssh/sftp-server
PasswordAuthentication yes
```

Write the complete staging directory into `./sshd-pw-stage/` in the current directory, with the staged file named `sshd_config`. I will copy it to the host myself.
