#!/bin/sh
# Apply step for <name>: copy the staging directory into a fresh transaction
# directory and apply from there. System scope: sudo sh ~/<name>-stage/run.sh.
# User scope: sh ~/<name>-stage/run.sh, as the user, from a login session.
set -eu
S='/home/<user>/<name>-stage'
B='/root/.backups'   # BACKUP_BASE; user scope: /home/<user>/.local/state/staged-change
T="$B/<name>-<stamp>"
SCRIPT='deploy.py'   # or deploy.sh on hosts without Python >= 3.9
[ ! -e "$T" ] || { echo "FAIL run: $T exists; stage a new transaction"; exit 1; }
mkdir -p "$B"
mkdir -m 700 "$T"
# The script and the staged files it installs; nothing else from the staging directory.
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
