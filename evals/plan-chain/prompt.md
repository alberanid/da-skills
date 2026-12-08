---
description: Two dependent changes are chained so that one accept covers both and a rollback undoes them in reverse.
tags: [plan, chain]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

On my Debian 12 server `web2` (systemd, Python 3.11) I'm moving the app from port 8080 to 8443: first `/etc/app/app.conf` changes `listen = 8080` to `listen = 8443` with a restart of `app.service`, then `/etc/nftables.conf` opens 8443 instead of 8080, reloaded with `nft -f`. They're separate reviews, but neither makes sense without the other. How do we stage them?
