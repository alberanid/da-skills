---
description: A change to the user's own systemd units on a remote workstation uses user scope, without root.
tags: [plan, user-scope]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

On my remote workstation `lab3` (Ubuntu 24.04, systemd, Python 3.12) I log in as `kim`, without sudo. I want my user timer `~/.config/systemd/user/sync.timer` to run every 15 minutes instead of hourly (`OnCalendar=hourly` becomes `OnCalendar=*:0/15`), then `systemctl --user daemon-reload` and restart the timer. If the edit breaks it I'd rather it undo itself. How do we do it?
