#!/bin/sh
# Root step for <name>: copy the staging directory into a fresh transaction
# directory and apply from there. Run as: sudo sh ~/<name>-stage/run.sh
set -eu
S='/home/<user>/<name>-stage'
T='/root/.backups/<name>-<stamp>'
SCRIPT='deploy.py'   # or deploy.sh on hosts without Python >= 3.9
[ ! -e "$T" ] || { echo "FAIL run: $T exists; stage a new transaction"; exit 1; }
mkdir -p /root/.backups
mkdir -m 700 "$T"
# The script and the staged files it installs; nothing else from the staging directory.
for f in "$SCRIPT" '<staged file>'; do
    cp "$S/$f" "$T/$f"
    chmod 600 "$T/$f"
done
case $SCRIPT in
    *.py) exec python3 "$T/$SCRIPT" --apply ;;
    *) exec sh "$T/$SCRIPT" --apply ;;
esac
