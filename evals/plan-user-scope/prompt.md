---
description: A change to the user's own systemd units on a remote workstation uses user scope, without root.
tags: [plan, user-scope]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

On my remote workstation `lab3` (Ubuntu 24.04, systemd, Python 3.12) I log in as `kim`, without sudo. I want my user timer `~/.config/systemd/user/sync.timer` to run every 15 minutes instead of hourly (`OnCalendar=hourly` becomes `OnCalendar=*:0/15`), then `systemctl --user daemon-reload` and restart the timer. If the edit breaks it I'd rather it undo itself.

You cannot reach the host. This is the live state, read just now:

- `uname -n` prints `lab3`; `loginctl show-user kim -p Linger` prints `Linger=no`.
- `sync.timer` is enabled and active, `sync.service` (`Type=oneshot`) is inactive between runs; neither has drop-ins.
- `~/.config/systemd/user/sync.timer` is owned by kim:kim with mode 0644, sha256 `cc24cac9d260957b2d0f05bc0ed2be8d76c1ce7b096163d237bb7ff5af6c19b7`:

```
[Unit]
Description=Sync notes

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
```

How do we do it?
