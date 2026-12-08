#!/bin/sh
# Root step for <name>: copy the staging directory into a fresh transaction
# directory and apply from there. Run as: sudo sh ~/<name>-stage/run.sh
set -eu
S='/home/<user>/<name>-stage'
T='/root/.backups/<name>-<stamp>'
[ ! -e "$T" ] || { echo "FAIL run: $T exists; stage a new transaction"; exit 1; }
mkdir -p /root/.backups
install -d -m 700 "$T"
# deploy.py and the staged files it installs; nothing else from the staging directory.
install -m 600 "$S/deploy.py" "$S/<staged file>" "$T/"
exec python3 "$T/deploy.py" --apply
