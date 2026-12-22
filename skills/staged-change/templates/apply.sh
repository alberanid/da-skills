#!/bin/sh
# Apply step for <name>: copy the transaction script and its staged files
# from the staging directory into a fresh transaction directory and apply
# from there, detached. System scope:
# sudo sh ~/.staged-change/stage/<name>/apply.sh. User scope:
# sh ~/.staged-change/stage/<name>/apply.sh, as the user, from a login session.
set -eu
S='/home/<user>/.staged-change/stage/<name>'   # /root/... when staged as root (OpenWrt, guests)
B='/root/.staged-change/transactions'   # BACKUP_BASE; user scope: /home/<user>/.staged-change/transactions
T="$B/<name>-<stamp>"
SCRIPT='deploy.py'   # or deploy.sh on hosts without Python >= 3.9
[ ! -e "$T" ] || { echo "FAIL apply.sh: $T exists; stage a new transaction"; exit 1; }
mkdir -p "$B"
mkdir -m 700 "$T"
# The script and the staged files it installs; nothing else from the staging
# directory. A file that the change removes has no staged file to list.
for f in "$SCRIPT" '<staged file>'; do
    cp "$S/$f" "$T/$f"
    chmod 600 "$T/$f"
done
# Detached: a session that drops mid-apply (an sshd or firewall change) does
# not stop it. The output arrives when the apply ends; if the session is gone
# by then, it is in $T/apply.log.
case $SCRIPT in
    *.py) exec python3 "$T/$SCRIPT" --apply-detached ;;
    *) exec sh "$T/$SCRIPT" --apply-detached ;;
esac
