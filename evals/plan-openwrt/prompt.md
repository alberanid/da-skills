---
description: An OpenWrt host gets the POSIX sh variant, with no Python and no systemd.
tags: [plan, openwrt]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
---

My access point `ap2` runs OpenWrt 24.10 (BusyBox, procd, no Python). I need to change `/etc/config/wireless`: `option channel '6'` becomes `option channel '11'` on radio0, then `wifi reload`. I'm connected over that Wi-Fi, so a bad change could cut me off. Plan it.
