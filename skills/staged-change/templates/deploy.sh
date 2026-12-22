#!/bin/sh
# Transaction script for one staged change: <describe the change>.
#
# POSIX sh variant of deploy.py for hosts without Python >= 3.9 (OpenWrt,
# BusyBox, Alpine): same modes, transaction directory, JSON markers and
# PASS/FAIL lines. Runs from its transaction directory
# BACKUP_BASE/<name>-<stamp>/, next to the staged files it installs, where
# apply.sh copies it from the staging directory and starts --apply-detached:
# as root in system scope, as the files' owner in user scope. Single use: stage a new transaction to retry.
# Needs only the BusyBox applets listed in REFERENCE.md; uses flock when
# present (a mkdir lock otherwise), and systemd-run, or a background sleep
# without systemd, for the timer.
#
#   --check     read-only preflight (drift, validators, health); runs from the
#               staging directory too, without root where the files are readable
#   --diff      read-only: what --apply would change in each file; like --check,
#               from the staging directory too
#   --apply     save originals, arm the timed rollback, install, reload, verify;
#               a failure rolls back at once
#   --apply-detached
#               run --apply where a lost session cannot stop it (a transient
#               unit, or a hangup-proof background shell); wait for it and
#               print its output (apply.log, apply.exit)
#   --verify    re-run the checks and rewrite verified.json
#   --extend [SECONDS]
#               re-arm the timed rollback SECONDS (default ROLLBACK_AFTER) from
#               now: the new timer is armed before the old one is cancelled
#   --accept    verify, mark accepted, cancel the timed rollback
#   --rollback  restore the originals; refused once accepted
#   --status    read-only: markers, timer state, rollback time, detached apply
#   --expire [GENERATION]
#               run by the timer: ON_EXPIRY decides between rollback and accept;
#               does nothing when --extend has replaced that timer
#   --boot      run at boot while the change is pending: ON_BOOT decides
#
# Every mode ends on one PASS or FAIL line (--apply: Applied); FAIL exits 1.
# The modes that change state also send these lines to syslog (SYSLOG). Above
# that line, --apply and --rollback list what they did, --status describes the
# state, and the modes a person runs list the commands for the next steps.
#
# shellcheck disable=SC2329 # modes are dispatched by name: "${MODE#--}"
# shellcheck disable=SC2015 # "a && b || err ...": any failed step reports
set -u

# >>> change config: fill in for this change
HOST=example                 # must equal `uname -n` on the target
# system: root, the system manager. user: files the user owns and their
# `systemctl --user` units, run as that user; needs lingering with systemd.
SCOPE=system
# A literal path, not $HOME or $XDG_*: the timer's environment differs. User
# scope: /home/<user>/.staged-change/transactions.
BACKUP_BASE=/root/.staged-change/transactions
REQUIRE_ROOT=1               # system scope; user scope refuses root
ROLLBACK_AFTER=600           # seconds until the automatic rollback
PROBE_WAIT=30                # seconds probes() may take to answer as before after a reload
# Result lines of the changing modes go to syslog through `logger`, tagged
# staged-change: `logread -e staged-change`, `journalctl -t staged-change`.
SYSLOG=1
# When the timer fires unaccepted: rollback, or verify (accept if --verify
# passes, roll back if not). verify needs probes(); it cannot see a change
# that cuts remote access while the host still looks healthy to itself, so it
# is only for changes that cannot cut that access.
ON_EXPIRY=rollback
# A reboot ends the timer. While the change is pending, a boot hook then
# rolls it back (rollback), or re-arms a full window once and rolls back on
# any later boot (rearm: for a change read back after an intended reboot).
# off installs no hook.
ON_BOOT=rollback
# The hook: a systemd unit, an OpenWrt init script enabled in rc.d, or an
# OpenRC local.d script (system scope only). auto: systemd when it supervises,
# else rc.d where INIT_DIR/rc.common exists, else local.d where INIT_DIR/local.d does.
BOOT_HOOK=auto
BOOT_UNIT_DIR=               # empty: /etc/systemd/system, or ~/.config/systemd/user
INIT_DIR=/etc                # holds init.d, rc.d, local.d and runlevels
SUPERVISOR=auto              # systemd, none (background sleep timer) or auto
# Evidence copies of the JSON markers, owned by the staging directory's
# owner, for read-back without root. Empty disables them.
STAGE_OUT=                   # e.g. /home/<user>/.staged-change/stage/<name>/out
# The transaction this one builds on, for dependent changes applied in order:
# its directory under BACKUP_BASE. --apply needs it applied and not rolled
# back; --accept and --extend act on it first; its rollback (manual, timer or
# boot) rolls this one back first. Empty: the transaction stands alone.
AFTER=                       # e.g. /root/.staged-change/transactions/<first>-<stamp>
# One line per file: live path, staged file next to this script, mode, owner,
# group (names or numeric ids), base, then optionally a validator. base is a
# sha256 prefix (>= 12 hex) of the live file the change was reviewed against,
# or - when the file must not exist yet; a mismatch is drift and refuses the
# apply. The validator
# is a syntax check run on the staged copy by --check and by --apply before
# arming: the rest of the line, split on blanks (no quoting), with %s replaced
# by the staged file's path. Paths: [A-Za-z0-9._/@:+-] only.
#   /etc/ssh/sshd_config sshd_config 0644 root root 0123456789ab sshd -t -f %s
# - as staged file, mode, owner and group removes the live file; base stays.
#   /etc/ssh/sshd_config.d/old.conf - - - - ba9876543210
FILES='
'
SECRET_FILES=''              # live paths whose content --diff does not print
UNITS=''                     # must be active before and after (waited for)
PROTECTED_PATHS=''           # other files that must keep content, mode, owner
PROTECTED_UNITS=''           # units that must not restart
# Units the change enables (systemctl enable after the file installs, before
# reload) or disables (before the files, which may remove the unit's); rollback
# restores the recorded is-enabled state. Only units that are enabled, disabled
# or (ENABLE: installed by FILES) not found yet. Needs systemd.
ENABLE=''
DISABLE=''
# Runtime sysctl values, one "key value" line each, set with sysctl -w after
# the file installs; rollback sets the recorded values back (deleting a
# sysctl.d file does not). Persist them with a sysctl.d file in FILES. System
# scope only.
#   vm.swappiness 10
SYSCTL='
'

# Run after installing, and reload() again after restoring. Validators that
# need the installed file (a config with includes: nft -c -f, nginx -t) go
# before the restarts. User scope: systemctl --user. Non-zero is a failure.
reload() {
    : # systemctl daemon-reload && systemctl restart example.service
}

# Run after restoring the originals. A && chain stops at its first failure:
# where a later command must run all the same, write one that does not:
# rc=0; a || rc=1; b || rc=1; return $rc
rollback_reload() {
    reload
}

# Without systemd, override these: OpenWrt `/etc/init.d/<svc> running`,
# OpenRC `rc-service <svc> status`. pidof changes when a daemon restarts.
unit_active() {
    if [ "$SUP" = systemd ]; then
        [ "$(sctl is-active "$1" 2>/dev/null)" = active ]
    else
        pidof "$1" >/dev/null
    fi
}

unit_start() {
    if [ "$SUP" = systemd ]; then
        sctl show "$1" -p ActiveEnterTimestampMonotonic --value
    else
        pidof "$1" || true
    fi
}

# Observable behaviour the change must leave unchanged: one "key value..."
# line each, e.g. DNS answers, routes, listening sockets.
probes() {
    :
}

# Print the PASS text when the change does what it is for; otherwise print
# the reason and return non-zero.
check_target() {
    echo 'staged files installed'
}

# Called when the timer or the boot hook rolled the change back, or failed
# to, with the final result line in $1: an alert nobody has to read the logs
# for, e.g. ntfy publish alerts "$1". Best effort: a non-zero return is
# reported on stderr and changes nothing else.
on_rollback() {
    :
}
# <<< change config

ROOT=$(cd "$(dirname "$0")" && pwd -P) || exit 1
SCRIPT=$ROOT/$(basename "$0")
TIMER=$(basename "$ROOT")-rollback
BOOT_UNIT=$(basename "$ROOT")-boot.service
if [ "$SCOPE" = user ]; then BOOT_TARGET=default.target; else BOOT_TARGET=multi-user.target; fi
MODE=${1:-}
ARG=${2:-}
ERR=
LAST=                        # the last result line say() printed
SUP=
HOOK=
ME=
NL='
'

err() {
    ERR=$*
    return 1
}

# Prints a line. A terminal that is gone (the session the change cut off) must
# not stop a rollback: only this subshell gets the SIGPIPE or the write error.
note() {
    (printf '%s\n' "$*") 2>/dev/null || :
}

# Prints a result line; the modes that take the lock also log it to syslog.
say() {
    note "$1"
    LAST=$1
    [ "$SYSLOG" = 1 ] || return 0
    case $MODE in --check | --diff | --status | --apply-detached) return 0 ;; esac
    command -v logger >/dev/null 2>&1 || return 0
    case $1 in FAIL*) _pri=user.err ;; *) _pri=user.notice ;; esac
    # Best effort: a missing syslog must not fail a rollback.
    logger -t staged-change -p "$_pri" "$(basename "$ROOT") $MODE: $1" 2>/dev/null || true
}

# Runs on_rollback() when an unattended mode (run by the timer or at boot)
# ended in a rollback or a FAIL.
notify() {
    case $MODE in --expire | --boot) ;; *) return 0 ;; esac
    case $LAST in FAIL* | 'PASS rolled back'*) ;; *) return 0 ;; esac
    on_rollback "$(basename "$ROOT") $MODE: $LAST" </dev/null || echo "on_rollback failed: exit $?" >&2
}

# The prefix for a command that needs this scope's privileges, as the
# next-step lines print it: sudo in system scope where it is installed.
as_root() {
    if [ "$SCOPE" = system ] && command -v sudo >/dev/null 2>&1; then printf 'sudo '; fi
}

# $1, quoted for the shell where it needs it.
shq() {
    case $1 in
        '' | *[!A-Za-z0-9._/@%+=:,-]*) printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")" ;;
        *) printf '%s' "$1" ;;
    esac
}

# The command that runs a mode of this script on the host.
command_for() { # mode [seconds]
    printf '%ssh %s %s\n' "$(as_root)" "$(shq "$SCRIPT")" "$*"
}

# Prints "label command" pairs above the result line, leaving out a pair whose
# command is empty. Not in the modes the timer and the boot hook run: nobody
# reads those as they happen.
next_steps() { # label command ...
    case $MODE in --expire | --boot) return 0 ;; esac
    [ -z "${STAGED_CHANGE_UNATTENDED:-}" ] || return 0 # chained from --expire or --boot
    _w=0 _label='' _any=''
    for _a in "$@"; do
        if [ -z "$_label" ]; then _label=$_a; continue; fi
        [ -z "$_a" ] || { _any=1; [ ${#_label} -le "$_w" ] || _w=${#_label}; }
        _label=
    done
    [ -n "$_any" ] || return 0
    note "Next, on $HOST:"
    _w=$((_w + 1))
    for _a in "$@"; do
        if [ -z "$_label" ]; then _label=$_a; continue; fi
        [ -z "$_a" ] || note "$(printf "  %-${_w}s %s" "$_label:" "$_a")"
        _label=
    done
}

# The ways out of a pending transaction.
pending_steps() {
    _ext=
    if timer_active; then _ext=$(command_for --extend "$ROLLBACK_AFTER"); fi
    next_steps 'accept (keep the change)' "$(command_for --accept)" \
        'roll back now' "$(command_for --rollback)" \
        "extend (new ${ROLLBACK_AFTER}s window)" "$_ext" \
        status "$(command_for --status)"
}

# Removing the staging directory (STAGE_OUT's parent) while it exists.
prune_steps() { # [label]
    _rm=
    if [ -n "$STAGE_OUT" ] && [ -d "$(dirname "$STAGE_OUT")" ]; then
        _rm="rm -r $(shq "$(dirname "$STAGE_OUT")")"
    fi
    next_steps "${1:-remove the staging directory}" "$_rm"
}

# From the staging directory, with apply.sh next to this script: the apply
# command, after the pairs given.
apply_steps() { # [label command]...
    case $ROOT/ in "$BACKUP_BASE"/*) return 0 ;; esac
    [ -f "$ROOT/apply.sh" ] || return 0
    next_steps "$@" "apply (rolls back after ${ROLLBACK_AFTER}s unless accepted)" \
        "$(as_root)sh $(shq "$ROOT/apply.sh")"
}

# How to pick up a detached apply that this session no longer follows.
follow_steps() {
    next_steps 'read its output' "$(as_root)cat $(shq "$ROOT/apply.log")" \
        status "$(command_for --status)"
}

# systemctl and systemd-run against the scope's manager.
sctl() {
    if [ "$SCOPE" = user ]; then systemctl --user "$@"; else systemctl "$@"; fi
}

srun() {
    if [ "$SCOPE" = user ]; then systemd-run --user "$@"; else systemd-run "$@"; fi
}

now() {
    date -u +%Y-%m-%dT%H:%M:%S+00:00
}

boot_id() {
    cat /proc/sys/kernel/random/boot_id 2>/dev/null || true
}

iso() { # epoch seconds
    date -u -d "@$1" +%Y-%m-%dT%H:%M:%S+00:00
}

sha() {
    _sha=$(sha256sum "$1") || return 1
    printf '%s\n' "${_sha%% *}"
}

# "mode owner group uid gid": mode zero-padded to four digits, an id without
# a name as the number.
metaof() {
    if command -v stat >/dev/null 2>&1; then
        _mt=$(stat -c '%a %U %G %u %g' "$1") || return 1
    else
        _mt=$(lsmeta "$1") || return 1
    fi
    # shellcheck disable=SC2086 # split the stat fields
    set -- $_mt
    _mode=$1
    while [ ${#_mode} -lt 4 ]; do _mode=0$_mode; done
    [ "$2" != UNKNOWN ] || set -- "$1" "$4" "$3" "$4" "$5"
    [ "$3" != UNKNOWN ] || set -- "$1" "$2" "$5" "$4" "$5"
    printf '%s %s %s %s %s\n' "$_mode" "$2" "$3" "$4" "$5"
}

# stat -c '%a %U %G %u %g' through ls -ld, for BusyBox builds without stat
# (OpenWrt's). ls prints the number for an id without a name.
lsmeta() {
    _ln=$(ls -ldn "$1") && _ls=$(ls -ld "$1") || return 1
    # shellcheck disable=SC2086 # split the ls fields
    set -- $_ln
    _perm=$1 _uid=$3 _gid=$4
    # shellcheck disable=SC2086
    set -- $_ls
    _rest=${_perm#?} _i=0 _bits=0 _special=0
    while [ "$_i" -lt 9 ]; do
        _c=${_rest%"${_rest#?}"} _rest=${_rest#?}
        case $_c in [rwxst]) _bits=$((_bits | (1 << (8 - _i)))) ;; esac
        case $_i$_c in 2[sS]) _special=$((_special | 4)) ;; 5[sS]) _special=$((_special | 2)) ;; 8[tT]) _special=$((_special | 1)) ;; esac
        _i=$((_i + 1))
    done
    printf '%o%03o %s %s %s %s\n' "$_special" "$_bits" "$3" "$4" "$_uid" "$_gid"
}

# The hash of a FILES line's live file once applied; - when it is removed.
staged_sha() { # src
    if [ "$1" = - ]; then echo -; else sha "$ROOT/$1"; fi
}

# "sha256 mode owner group"
statof() {
    _mt=$(metaof "$1") && _sum=$(sha "$1") || return 1
    printf '%s %s\n' "$_sum" "${_mt% * *}"
}

# "field live staged" for each of mode, owner, group of $1 that differs from
# mode $2, owner $3, group $4. Owner and group match by name or numeric id.
meta_changes() {
    _mt=$(metaof "$1") || return 1
    _want_mode=$2 _want_owner=$3 _want_group=$4
    # shellcheck disable=SC2086 # split "mode owner group uid gid"
    set -- $_mt
    [ "$1" = "$_want_mode" ] || echo "mode $1 $_want_mode"
    [ "$_want_owner" = "$2" ] || [ "$_want_owner" = "$4" ] || echo "owner $2 $_want_owner"
    [ "$_want_group" = "$3" ] || [ "$_want_group" = "$5" ] || echo "group $3 $_want_group"
}

# is-enabled; not-found for a unit without a unit file.
enablement() {
    _en=$(sctl is-enabled "$1" 2>/dev/null </dev/null)
    printf '%s\n' "${_en:-not-found}"
}

# Whether $1, the state of a DISABLE unit, is what the change wants: one whose
# unit file FILES removed is as disabled as it gets.
is_disabled() {
    case $1 in disabled | not-found) ;; *) return 1 ;; esac
}

squeeze() {
    printf '%s\n' "$1" | tr -s '\t ' '  '
}

# The running value, blanks squeezed (multi-value keys print tabs).
sysctl_get() {
    _sv=$(sysctl -n "$1" 2>/dev/null) || return 1
    squeeze "$_sv"
}

set_sysctl() { # key value
    _out=$(sysctl -w "$1=$2" 2>&1 </dev/null) || { err "command failed: sysctl -w $1=$2: $_out"; return; }
    note "set sysctl $1=$2"
}

# Calls "$1 key value" for every SYSCTL line; stops at the first failure.
each_sysctl() {
    _scb=$1
    while read -r _key _value; do
        [ -n "$_key" ] || continue
        "$_scb" "$_key" "$_value" </dev/null || return 1
    done <<EOF
$SYSCTL
EOF
}

js() {
    printf '"%s"' "$(printf '%s' "$1" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g')"
}

statjson() {
    _sj=$(statof "$1") || return 1
    # shellcheck disable=SC2086 # split "sha256 mode owner group"
    set -- $_sj
    printf '{"sha256": %s, "mode": %s, "owner": %s, "group": %s}' \
        "$(js "$1")" "$(js "$2")" "$(js "$3")" "$(js "$4")"
}

# Calls "$1 live src mode owner group base validator" for every FILES line;
# stops at the first failure.
each_file() {
    _cb=$1
    while read -r _live _src _mode _owner _group _base _val; do
        [ -n "$_live" ] || continue
        "$_cb" "$_live" "$_src" "$_mode" "$_owner" "$_group" "$_base" "$_val" </dev/null || return 1
    done <<EOF
$FILES
EOF
}

count_files() {
    _n=0
    while read -r _live _rest; do
        [ -n "$_live" ] && _n=$((_n + 1))
    done <<EOF
$FILES
EOF
    echo "$_n"
}

# Synced before the rename, so that a crash leaves the old content or the new,
# not the empty file that delayed allocation can leave. The new inode has no
# extended attributes but the policy's SELinux label: see not_kept().
put() { # src live mode owner group
    _tmp=$(mktemp "$(dirname "$2")/.$(basename "$2").XXXXXX") || return 1
    if cp "$1" "$_tmp" && chown "$4:$5" "$_tmp" && chmod "$3" "$_tmp" && { sync; mv -f "$_tmp" "$2"; }; then
        if command -v restorecon >/dev/null 2>&1; then
            restorecon "$2" >/dev/null 2>&1 </dev/null || note "warning: restorecon failed: $2"
        fi
        return 0
    fi
    rm -f "$_tmp"
    return 1
}

save() { # name json
    _tmp=$(mktemp "$ROOT/.$1.XXXXXX") && printf '%s\n' "$2" >"$_tmp" &&
        chmod 600 "$_tmp" && mv -f "$_tmp" "$ROOT/$1" || { err "cannot write $1"; return; }
    sync # a crash right after must not undo an accept or a re-arm
    # Best effort: a removed staging directory must not stop a mode.
    if [ -n "$STAGE_OUT" ] && ! _why=$(save_evidence "$1" "$2" 2>&1); then
        note "warning: no evidence copy of $1: $_why" >&2
    fi
    return 0
}

save_evidence() { # name json; prints why it failed
    if [ -L "$STAGE_OUT" ] || [ -L "$(dirname "$STAGE_OUT")" ]; then
        echo "evidence directory is a symlink: $STAGE_OUT"
        return 1
    fi
    [ -d "$(dirname "$STAGE_OUT")" ] || { echo "no staging directory for $STAGE_OUT"; return 1; }
    _own=$(metaof "$(dirname "$STAGE_OUT")") || return 1
    _own=${_own#* * * }
    _own=${_own% *}:${_own#* }
    { [ -d "$STAGE_OUT" ] || mkdir -m 700 "$STAGE_OUT"; } && chown "$_own" "$STAGE_OUT" &&
        _tmp=$(mktemp "$STAGE_OUT/.$1.XXXXXX") && printf '%s\n' "$2" >"$_tmp" &&
        chown "$_own" "$_tmp" && chmod 600 "$_tmp" && mv -f "$_tmp" "$STAGE_OUT/$1"
}

invariants() {
    for _p in $PROTECTED_PATHS; do
        if [ -e "$_p" ]; then
            echo "paths.$_p $(statof "$_p")"
        else
            echo "paths.$_p absent"
        fi
    done
    for _u in $PROTECTED_UNITS; do
        echo "unit_starts.$_u $(unit_start "$_u")"
    done
    probes | sed 's/^/probes./'
}

# Keys of lines in $1 missing from $2, appended to $_keys.
diffkeys() {
    while IFS= read -r _line; do
        grep -Fxq -- "$_line" "$2" && continue
        _key=${_line%% *}
        case ", $_keys, " in
            *", $_key, "*) ;;
            *) _keys=${_keys:+$_keys, }$_key ;;
        esac
    done <"$1"
}

changed() {
    _keys=
    diffkeys "$1" "$2"
    diffkeys "$2" "$1"
    printf '%s' "$_keys"
}

# Seconds since boot: unlike date, it does not jump when NTP sets the clock.
uptime_s() {
    read -r _up _ </proc/uptime && echo "${_up%%.*}"
}

# Changed invariant keys. A service may need a moment after its reload: while
# nothing but probes() differs, retry for PROBE_WAIT seconds. A changed path or
# start time does not come back.
invariant_changes() {
    _until=$(($(uptime_s) + PROBE_WAIT))
    while :; do
        _diff=$(compare_invariants)
        case ", $_diff" in ', ' | *', paths.'* | *', unit_starts.'*) break ;; esac
        [ "$(uptime_s)" -lt "$_until" ] || break
        sleep 1
    done
    printf '%s' "$_diff"
}

# Changed invariant keys now. Unit start times only compare within one boot.
compare_invariants() {
    invariants >"$ROOT/invariants.after"
    if [ "$(cat "$ROOT/boot_id" 2>/dev/null)" = "$(boot_id)" ]; then
        changed "$ROOT/invariants.before" "$ROOT/invariants.after"
        return
    fi
    grep -v '^unit_starts\.' "$ROOT/invariants.before" >"$ROOT/invariants.before.reboot"
    grep -v '^unit_starts\.' "$ROOT/invariants.after" >"$ROOT/invariants.after.reboot"
    changed "$ROOT/invariants.before.reboot" "$ROOT/invariants.after.reboot"
}

wait_units() {
    for _u in $UNITS; do
        _try=0
        until unit_active "$_u"; do
            _try=$((_try + 1))
            [ "$_try" -le 30 ] || { err "not ready after 30s: unit active: $_u"; return; }
            sleep 1
        done
    done
}

# The armed timer from timer.id ("id generation rollback_at"): a unit name
# with systemd, the PID of the background sleep without. --extend replaces it.
timer_rec() {
    TIMER_ID=$TIMER TIMER_GEN=0 TIMER_AT=
    [ ! -f "$ROOT/timer.id" ] || read -r TIMER_ID TIMER_GEN TIMER_AT <"$ROOT/timer.id"
}

# True while PID $1 is the background shell started as `sh -c ... $2 ... $SCRIPT`
# (a zombie has an empty cmdline). The process may exit while its cmdline is
# read (disarm() waits on a timer it killed): that is "not running", silently.
running_as() { # pid tag
    case $1 in '' | *[!0-9]*) return 1 ;; esac
    _cmd=$({ tr '\000' ' ' <"/proc/$1/cmdline"; } 2>/dev/null) || return 1
    case $_cmd in
        *"$2 "*"$SCRIPT "*) return 0 ;;
    esac
    return 1
}

# The armed timer as the result lines name it: the unit, as deploy.py names
# it, or the sleep timer's PID.
timer_name() {
    if [ "$SUP" = systemd ]; then echo "$TIMER_ID.timer"; else echo "PID $TIMER_ID"; fi
}

timer_active() { # [id]
    if [ $# -eq 0 ]; then timer_rec; set -- "$TIMER_ID"; fi
    if [ "$SUP" = systemd ]; then
        [ "$(sctl is-active "$1.timer" 2>/dev/null)" = active ]
    else
        running_as "$1" rollback-timer
    fi
}

arm() { # seconds generation; records the timer in timer.id and timer.json
    _unit=$TIMER
    [ "$2" = 0 ] || _unit=$TIMER-$2
    _armed=$(date -u +%s)
    if [ "$SUP" = systemd ]; then
        # AccuracySec: systemd may otherwise fire up to a minute after rollback_at.
        _out=$(srun --unit="$_unit" --on-active="${1}s" --timer-property=AccuracySec=1s \
            /bin/sh "$SCRIPT" --expire "$2" 2>&1) || { err "command failed: systemd-run: $_out"; return; }
    else
        # SIGHUP stays ignored across exec, so the timer outlives the session
        # (nohup is missing from some BusyBox builds). fd 9 (the flock) is
        # closed so the timer cannot hold the lock. The sleep runs in the
        # background so that disarm()'s TERM, which interrupts wait, also
        # stops it; a foreground sleep would outlive its shell.
        # shellcheck disable=SC2016 # expanded by the timer's own shell
        sh -c 'trap "" HUP; sleep "$1" & s=$!; trap "kill $s 2>/dev/null; exit 143" TERM; wait "$s"; exec sh "$2" --expire "$3"' rollback-timer \
            "$1" "$SCRIPT" "$2" </dev/null >>"$ROOT/rollback.log" 2>&1 9<&- &
        _unit=$!
    fi
    _at=$(iso $((_armed + $1))) && printf '%s %s %s\n' "$_unit" "$2" "$_at" >"$ROOT/timer.id.tmp" &&
        mv -f "$ROOT/timer.id.tmp" "$ROOT/timer.id" || { err "cannot record timer $_unit"; return; }
    save timer.json "{\"timer\": $(js "$_unit"), \"generation\": $2, \"seconds\": $1, \"armed_at\": $(js "$(iso "$_armed")"), \"rollback_at\": $(js "$_at")}"
}

# BOOT_FILE, the hook, and BOOT_LINK, what enables it (local.d: the same file).
boot_paths() {
    _name=staged-change-$(basename "$ROOT")
    case $HOOK in
        rc.d)
            BOOT_FILE=$INIT_DIR/init.d/$_name
            BOOT_LINK=$INIT_DIR/rc.d/S99$_name
            ;;
        local.d)
            BOOT_FILE=$INIT_DIR/local.d/$_name.start
            BOOT_LINK=$BOOT_FILE
            ;;
        *)
            _units=$BOOT_UNIT_DIR
            if [ -z "$_units" ]; then
                if [ "$SCOPE" = user ]; then _units=$HOME/.config/systemd/user; else _units=/etc/systemd/system; fi
            fi
            BOOT_FILE=$_units/$BOOT_UNIT
            BOOT_LINK=$_units/$BOOT_TARGET.wants/$BOOT_UNIT
            ;;
    esac
}

# The hook's content. systemd: a oneshot unit. Init scripts start --boot in
# the background, so that the boot does not wait for a rollback and an init
# timeout (procd's) cannot cut it short; its output goes to boot.log.
boot_text() {
    _run="[ ! -f '$SCRIPT' ] || /bin/sh '$SCRIPT' --boot </dev/null >>'$ROOT/boot.log' 2>&1 &"
    case $HOOK in
        rc.d) printf '#!/bin/sh /etc/rc.common\n# staged-change boot check for %s\nSTART=99\n\nboot() {\n    %s\n}\n' \
            "$(basename "$ROOT")" "$_run" ;;
        local.d) printf '#!/bin/sh\n# staged-change boot check for %s\n%s\n' "$(basename "$ROOT")" "$_run" ;;
        *)
            _esc=$(printf '%s' "$SCRIPT" | sed 's/%/%%/g')
            printf '[Unit]\nDescription=staged-change boot check for %s\nConditionPathExists=%s\nAfter=%s\n\n[Service]\nType=oneshot\nExecStart=/bin/sh "%s" --boot\n' \
                "$(basename "$ROOT")" "$_esc" "$BOOT_TARGET" "$_esc"
            ;;
    esac
}

# Installs and enables the hook that runs --boot at the next boot. Written as
# files only: the running init need not load it (no daemon-reload).
boot_install() {
    boot_paths
    case $SCRIPT in *"'"*) err "boot hook: a quote in the transaction path: $SCRIPT"; return ;; esac
    _perm=755
    [ "$HOOK" != systemd ] || _perm=644
    mkdir -p "$(dirname "$BOOT_FILE")" "$(dirname "$BOOT_LINK")" &&
        _tmp=$(mktemp "$(dirname "$BOOT_FILE")/.$(basename "$BOOT_FILE").XXXXXX") || { err "cannot install boot hook $BOOT_FILE"; return; }
    if boot_text >"$_tmp" && chmod "$_perm" "$_tmp" && mv -f "$_tmp" "$BOOT_FILE" &&
        { [ "$BOOT_LINK" = "$BOOT_FILE" ] || [ -L "$BOOT_LINK" ] || ln -s "$BOOT_FILE" "$BOOT_LINK"; }; then
        return 0
    fi
    rm -f "$_tmp"
    err "cannot install boot hook $BOOT_FILE"
}

boot_remove() {
    boot_paths
    rm -f "$BOOT_LINK" "$BOOT_FILE" || err "cannot remove boot hook $BOOT_FILE"
}

disarm() { # [id]
    if [ $# -eq 0 ]; then timer_rec; set -- "$TIMER_ID"; fi
    if [ "$SUP" = systemd ]; then
        sctl stop "$1.timer" >/dev/null 2>&1
    elif timer_active "$1"; then
        kill "$1"
    fi
    _try=0
    while timer_active "$1"; do
        _try=$((_try + 1))
        [ "$_try" -le 5 ] || { err "rollback timer still active: $1"; return; }
        sleep 1
    done
}

# Serializes modes: a rollback fired by the timer waits for a running
# --accept, then finds ACCEPTED.json and refuses.
lock() {
    if command -v flock >/dev/null 2>&1; then
        exec 9<"$ROOT" && flock 9 && return 0
        err "cannot lock $ROOT"
        return
    fi
    mklock "$ROOT" || return
    trap 'rm -rf "$ROOT/.lock"' EXIT
}

# The lock without flock: a .lock directory in transaction directory $1,
# holding the PID and the boot id. One left by a holder that died is taken
# over: its PID is gone, or is of an earlier boot and may be another process's
# now, or was never written (a crash; a live holder writes it at once).
mklock() {
    _try=0 _blank=0
    until mkdir "$1/.lock" 2>/dev/null; do
        _holder='' _hboot=''
        { read -r _holder _hboot <"$1/.lock/pid"; } 2>/dev/null
        if [ -n "$_holder" ]; then _blank=0; else _blank=$((_blank + 1)); fi
        if [ "$_blank" -gt 5 ] || { [ -n "$_holder" ] &&
            { [ "$_hboot" != "$(boot_id)" ] || ! kill -0 "$_holder" 2>/dev/null; }; }; then
            rm -rf "$1/.lock"
            _blank=0
            continue
        fi
        _try=$((_try + 1))
        [ "$_try" -le 900 ] || { err "lock held: $1/.lock"; return; }
        sleep 1
    done
    echo "$$ $(boot_id)" >"$1/.lock/pid"
}

# Runs a mode of another transaction's script, its output passed through;
# STAGED_CHANGE_CHAINED tells it that this transaction gives the next steps,
# STAGED_CHANGE_UNATTENDED that the timer or the boot hook runs the chain.
run_tx() { # dir mode [seconds]
    _dir=$1
    shift
    _unattended=${STAGED_CHANGE_UNATTENDED:-}
    case $MODE in --expire | --boot) _unattended=1 ;; esac
    if [ -f "$_dir/deploy.py" ]; then
        STAGED_CHANGE_CHAINED=1 STAGED_CHANGE_UNATTENDED=$_unattended python3 "$_dir/deploy.py" "$@" </dev/null 9<&-
    elif [ -f "$_dir/deploy.sh" ]; then
        STAGED_CHANGE_CHAINED=1 STAGED_CHANGE_UNATTENDED=$_unattended sh "$_dir/deploy.sh" "$@" </dev/null 9<&-
    else
        echo "no deploy.py or deploy.sh in $_dir"
        return 1
    fi
}

# Adds this transaction to AFTER/dependents under AFTER's lock, so that a
# rollback of AFTER, running or about to, sees it or sees it never applied.
register() {
    [ -d "$AFTER" ] || { err "AFTER not applied: $AFTER missing"; return; }
    if command -v flock >/dev/null 2>&1; then
        { flock 8 || { err "cannot lock $AFTER"; return; }; add_dependent; } 8<"$AFTER"
        return
    fi
    mklock "$AFTER" || return
    add_dependent
    _rc=$?
    rm -rf "$AFTER/.lock"
    return "$_rc"
}

add_dependent() {
    [ -f "$AFTER/before.json" ] || { err "AFTER not applied: $AFTER"; return; }
    [ ! -e "$AFTER/ROLLED_BACK.json" ] || { err "AFTER rolled back: $AFTER"; return; }
    echo "$ROOT" >>"$AFTER/dependents" || err "cannot write $AFTER/dependents"
}

# --accept and --extend act on AFTER before this transaction takes its own
# lock: a rollback of AFTER holds AFTER's lock and waits for this one's.
chain_first() {
    [ -n "$AFTER" ] && [ -f "$AFTER/before.json" ] || return 0
    case $MODE in
        --accept)
            [ -e "$AFTER/ACCEPTED.json" ] || run_tx "$AFTER" --accept ||
                err "AFTER not accepted: $AFTER"
            ;;
        --extend)
            [ -e "$AFTER/ACCEPTED.json" ] || [ -e "$AFTER/ROLLED_BACK.json" ] ||
                run_tx "$AFTER" --extend ${ARG:+"$ARG"} || err "AFTER not extended: $AFTER"
            ;;
    esac
}

problem() {
    PROBLEMS=${PROBLEMS:+$PROBLEMS; }$*
}

# Runs validator words $2 with the first %s of each word replaced by path $1.
validate_file() (
    _path=$1 _cmd=$2
    set -f
    set --
    # shellcheck disable=SC2086 # the validator is split into words on purpose
    for _w in $_cmd; do
        case $_w in *%s*) _w=${_w%%"%s"*}$_path${_w#*"%s"} ;; esac
        set -- "$@" "$_w"
    done
    "$@"
)

# The extended attributes of $1 that put() loses, as far as the host has tools
# that show them (BusyBox has none).
not_kept() {
    _lost=
    if command -v getfattr >/dev/null 2>&1; then
        while read -r _x; do
            case $_x in '' | '#'* | security.selinux | security.ima | security.evm) continue ;; esac
            _lost=${_lost:+$_lost, }$_x
        done <<EOF
$(getfattr -m - --absolute-names "$1" 2>/dev/null)
EOF
    elif command -v getfacl >/dev/null 2>&1 && [ -n "$(getfacl -s "$1" 2>/dev/null)" ]; then
        _lost='POSIX ACL'
    fi
    if command -v restorecon >/dev/null 2>&1 && [ -n "$(restorecon -n -v "$1" 2>/dev/null)" ]; then
        _lost="${_lost:+$_lost, }non-default SELinux label"
    fi
    [ -z "$_lost" ] || note "warning: not kept on $1: $_lost"
}

pre_removal() { # live base
    [ "$2" != - ] || problem "removing a file needs its base: $1"
    if [ "$SCOPE" = user ] && [ -f "$1" ]; then
        case $(metaof "$1") in
            *" $(id -u) "*) ;;
            *) problem "user scope removes files owned by $ME only: $1" ;;
        esac
    fi
}

pre_staged() { # live src mode owner group base validator
    [ "$SCOPE" != user ] || [ "$4" = "$ME" ] || [ "$4" = "$(id -u)" ] ||
        problem "user scope installs files owned by $ME only: $1"
    if [ ! -f "$ROOT/$2" ]; then
        problem "staged file missing: $2"
    elif [ -n "$7" ]; then
        case $7 in
            *%s*)
                VALIDATED=$((VALIDATED + 1))
                _vout=$(validate_file "$ROOT/$2" "$7" 2>&1) ||
                    problem "validate failed: $1: $(printf '%s\n' "${_vout:-exit $?}" | head -n 1 | cut -c 1-200)"
                ;;
            *) problem "validate needs a %s argument: $1" ;;
        esac
    fi
    case $3 in
        [0-7][0-7][0-7][0-7]) ;;
        *) problem "mode must be four octal digits: $1" ;;
    esac
}

pre_file() { # live src mode owner group base validator
    case $1$2 in
        *[!A-Za-z0-9._/@:+-]*) problem "unsupported characters in path: $1"; return 0 ;;
    esac
    if [ "$2" != - ]; then
        pre_staged "$@"
    else
        pre_removal "$1" "$6"
        [ "$6" != - ] || return 0
    fi
    if [ "$6" != - ]; then
        case $6 in
            *[!0-9a-f]*) problem "base must be >= 12 lowercase hex: $1" ;;
            *) [ ${#6} -ge 12 ] || problem "base must be >= 12 lowercase hex: $1" ;;
        esac
    fi
    if [ -L "$1" ]; then
        problem "live path is a symlink: $1"
    elif [ "$6" != - ]; then
        if [ ! -f "$1" ]; then
            problem "live file missing: $1"
        elif ! _cur=$(sha "$1" 2>/dev/null); then
            problem "unreadable without root: $1"
        else
            case $_cur in
                "$6"*) not_kept "$1" ;;
                *) problem "live file differs from reviewed base: $1" ;;
            esac
        fi
    elif [ -e "$1" ]; then
        problem "live file exists, expected absent: $1"
    fi
}

pre_sysctl() { # key value
    [ "$SCOPE" = system ] || problem "SYSCTL needs system scope: $1"
    sysctl_get "$1" >/dev/null || problem "unknown sysctl key: $1"
}

# $1 with its directory resolved: /lib and /usr/lib may be one directory.
canon() {
    if _cdir=$(cd "$(dirname "$1")" 2>/dev/null && pwd -P); then
        printf '%s/%s\n' "${_cdir%/}" "$(basename "$1")"
    else
        printf '%s\n' "$1"
    fi
}

# What pending transaction $1 changed, from section $2 of its before.json
# (previous, enablement or sysctl), one name per line. deploy.sh has the same
# in text files; deploy.py indents its JSON by two spaces a level.
recorded() { # dir section
    if [ -f "$1/previous/index" ]; then
        case $2 in previous) _list=$1/previous/index ;; *) _list=$1/previous/$2 ;; esac
        [ ! -f "$_list" ] || cut -d ' ' -f 1 "$_list"
    else
        sed -n "/^  \"$2\": {\$/,/^  }/s/^    \"\([^\"]*\)\": .*/\1/p" "$1/before.json"
    fi
}

taken_file() { # live src ...
    case $_theirs in *"$NL$(canon "$1")$NL"*) _taken=${_taken:+$_taken, }$1 ;; esac
}

taken_name() { # unit, or sysctl key and value
    case $_theirs in *"$NL$1$NL"*) _taken=${_taken:+$_taken, }$1 ;; esac
}

unread() { # path
    if [ "$MODE" = --check ]; then
        echo "not checked without root: pending transactions under $BACKUP_BASE"
    else
        problem "cannot read pending transactions: $1"
    fi
}

# Reports pending transactions that already changed a file, unit or sysctl key
# of this one. Each rollback puts back what its own apply found, so out of
# order the later one would restore the earlier one's version, with no timer
# left to undo it. The AFTER chain rolls back in order and may share them.
pre_overlap() {
    _d=$BACKUP_BASE
    until [ -e "$_d" ]; do _d=$(dirname "$_d"); done
    if [ ! -x "$_d" ] || { [ "$_d" = "$BACKUP_BASE" ] && [ ! -r "$_d" ]; }; then
        unread "$_d"
        return
    fi
    _others=
    for _d in "$BACKUP_BASE"/*; do
        [ -d "$_d" ] && [ "$_d" != "$ROOT" ] || continue
        [ -x "$_d" ] || { unread "$_d"; return; }
        [ ! -f "$_d/before.json" ] || settled "$_d" >/dev/null || _others=$_others$_d$NL
    done
    _chain=$AFTER _grown=$AFTER
    while [ -n "$_grown" ]; do
        _grown=
        while IFS= read -r _d; do
            [ -n "$_d" ] && [ -f "$_d/dependents" ] || continue
            case $NL$_chain$NL in *"$NL$_d$NL"*) continue ;; esac
            # -F takes the chain as one pattern per line.
            if grep -Fxq -- "$_chain" "$_d/dependents"; then _chain=$_chain$NL$_d _grown=1; fi
        done <<EOF
$_others
EOF
    done
    while IFS= read -r _d; do
        [ -n "$_d" ] || continue
        case $NL$_chain$NL in *"$NL$_d$NL"*) continue ;; esac
        grep -q '"previous": {' "$_d/before.json" 2>/dev/null ||
            { problem "damaged before.json in pending transaction $_d"; continue; }
        _taken=
        _theirs=$NL$(recorded "$_d" previous | while IFS= read -r _p; do canon "$_p"; done)$NL
        each_file taken_file
        _theirs=$NL$(recorded "$_d" enablement)$NL
        for _u in $ENABLE $DISABLE; do taken_name "$_u"; done
        _theirs=$NL$(recorded "$_d" sysctl)$NL
        each_sysctl taken_name
        [ -z "$_taken" ] || problem "pending transaction $_d already changed $_taken:" \
            'accept it or roll it back first, or chain with AFTER'
    done <<EOF
$_others
EOF
}

preflight() {
    PROBLEMS=
    VALIDATED=0
    pre_overlap
    each_file pre_file
    for _u in $UNITS; do
        unit_active "$_u" || problem "unit not active: $_u"
    done
    if timer_active; then problem "rollback timer already armed: $TIMER"; fi
    for _u in $ENABLE $DISABLE; do
        [ "$SUP" = systemd ] || { problem "ENABLE and DISABLE need systemd: $_u"; continue; }
        _st=$(enablement "$_u")
        case $_st in
            enabled | disabled) ;;
            not-found) case " $DISABLE " in *" $_u "*) problem "enablement not-found, not enabled or disabled: $_u" ;; esac ;;
            *) problem "enablement $_st, not enabled or disabled: $_u" ;;
        esac
    done
    each_sysctl pre_sysctl
    if [ "$ON_BOOT" != off ]; then
        case $HOOK in
            none) problem "ON_BOOT needs a boot hook (systemd, $INIT_DIR/rc.common or $INIT_DIR/local.d): set ON_BOOT=off on this host (no rollback after a reboot)" ;;
            systemd) ;;
            *) [ "$SCOPE" = system ] || problem "ON_BOOT in user scope needs systemd: $HOOK is system-wide; set ON_BOOT=off" ;;
        esac
        [ "$HOOK" != local.d ] || [ -e "$INIT_DIR/runlevels/default/local" ] ||
            problem 'OpenRC local service not in the default runlevel (rc-update add local default): the boot hook would not run'
    fi
    if [ "$ON_EXPIRY" = verify ] && [ -z "$(probes)" ]; then
        problem 'ON_EXPIRY=verify needs probes(): verify would accept on file hashes alone'
    fi
    if [ "$SCOPE" = user ] && [ "$SUP" = systemd ] &&
        [ "$(loginctl show-user "$ME" -p Linger --value 2>/dev/null)" != yes ]; then
        problem "user scope needs lingering (loginctl enable-linger $ME): without it the rollback timer stops with the last session"
    fi
}

check() {
    preflight
    [ -z "$PROBLEMS" ] || { err "$PROBLEMS"; return; }
    _nunits=0
    for _u in $UNITS; do _nunits=$((_nunits + 1)); done
    apply_steps 'show what the apply changes' "sh $(shq "$SCRIPT") --diff"
    say "PASS preflight: $(count_files) files match their reviewed base, $VALIDATED validated, $_nunits units active"
}

# True when file $1 holds a NUL byte: removing NULs changes its hash.
binary() {
    [ "$(tr -d '\000' <"$1" | sha256sum)" != "$(sha256sum <"$1")" ]
}

diff_file() { # live src mode owner group base validator
    _from=$1 _to="$1 (staged)" _new=$ROOT/$2 _lines=
    if [ "$2" = - ]; then
        _to=/dev/null _new=/dev/null _osha=-
        if [ -e "$1" ]; then
            _osha=$(sha "$1" 2>/dev/null) || { problem "unreadable without root: $1"; return 0; }
            _lines="$1: removed$NL"
        fi
    elif [ ! -f "$_new" ]; then
        problem "staged file missing: $2"
        return 0
    elif [ -e "$1" ]; then
        _osha=$(sha "$1" 2>/dev/null) && _meta=$(meta_changes "$1" "$3" "$4" "$5") ||
            { problem "unreadable without root: $1"; return 0; }
        while read -r _field _was _will; do
            [ -z "$_field" ] || _lines="$_lines$1: $_field $_was -> $_will$NL"
        done <<EOF
$_meta
EOF
    else
        _from=/dev/null _osha=
        _lines="$1: new file, mode $3 $4:$5$NL"
    fi
    if [ "$(staged_sha "$2")" != "$_osha" ]; then
        case " $SECRET_FILES " in
            *" $1 "*) _lines="$_lines$1: content differs (secret: not shown)$NL" ;;
            *)
                if binary "$_new" || { [ -n "$_osha" ] && binary "$1"; }; then
                    _lines="${_lines}Binary files $_from and $_to differ$NL"
                    DIFFER=$((DIFFER + 1))
                    printf '%s' "$_lines"
                    return 0
                fi
                if command -v diff >/dev/null 2>&1; then
                    _out=$(diff -u -L "$_from" -L "$_to" "$_from" "$_new")
                    [ $? -le 1 ] || { problem "diff failed: $1"; return 0; }
                    _lines="$_lines$_out$NL"
                else # OpenWrt's BusyBox: diff a read-back copy elsewhere
                    _lines="$_lines$1: content differs (no diff command to show it)$NL"
                fi
                ;;
        esac
    fi
    [ -n "$_lines" ] || return 0
    DIFFER=$((DIFFER + 1))
    printf '%s' "$_lines"
}

diff_sysctl() { # key value
    _cur=$(sysctl_get "$1") || { problem "unknown sysctl key: $1"; return 0; }
    [ "$_cur" = "$(squeeze "$2")" ] || echo "sysctl $1: $_cur -> $2"
}

# --diff: what --apply would change in each file, as the file is now.
show_diff() {
    PROBLEMS=
    DIFFER=0
    each_file diff_file
    for _u in $ENABLE; do
        _st=$(enablement "$_u")
        [ "$_st" = enabled ] || echo "$_u: $_st -> enabled"
    done
    for _u in $DISABLE; do
        _st=$(enablement "$_u")
        is_disabled "$_st" || echo "$_u: $_st -> disabled"
    done
    each_sysctl diff_sysctl
    [ -z "$PROBLEMS" ] || { err "$PROBLEMS"; return; }
    apply_steps
    say "PASS diff: $DIFFER of $(count_files) files differ"
}

ver_file() { # live src mode owner group base validator
    if [ "$2" = - ]; then
        [ ! -e "$1" ] && [ ! -L "$1" ] || { err "live file exists, expected removed: $1"; return; }
        FILES_JSON="${FILES_JSON:+$FILES_JSON, }$(js "$1"): null"
        return 0
    fi
    [ -f "$1" ] && [ "$(sha "$1")" = "$(sha "$ROOT/$2")" ] && _meta=$(meta_changes "$1" "$3" "$4" "$5") &&
        [ -z "$_meta" ] ||
        { err "live file does not match staged content/mode/owner: $1"; return; }
    FILES_JSON="${FILES_JSON:+$FILES_JSON, }$(js "$1"): $(statjson "$1")"
}

ver_sysctl() { # key value
    _cur=$(sysctl_get "$1")
    [ "$_cur" = "$(squeeze "$2")" ] || err "sysctl $1 is $_cur, expected $2"
}

verify() {
    [ -f "$ROOT/before.json" ] || { err "before.json missing: this transaction was never applied"; return; }
    FILES_JSON=
    each_file ver_file || return
    for _u in $ENABLE; do
        _st=$(enablement "$_u")
        [ "$_st" = enabled ] || { err "unit $_st, expected enabled: $_u"; return; }
    done
    for _u in $DISABLE; do
        _st=$(enablement "$_u")
        is_disabled "$_st" || { err "unit $_st, expected disabled: $_u"; return; }
    done
    each_sysctl ver_sysctl || return
    wait_units || return
    _diff=$(invariant_changes)
    [ -z "$_diff" ] || { err "invariants changed: $_diff"; return; }
    _what=$(check_target) || { err "${_what:-check_target failed}"; return; }
    save verified.json "{\"at\": $(js "$(now)"), \"transaction\": $(js "$ROOT"), \"target\": $(js "$_what"), \"files\": {$FILES_JSON}, \"invariants_unchanged\": true}" || return
    # A person running --verify on a pending change decides next.
    if [ "$MODE" = --verify ] && ! settled >/dev/null; then pending_steps; fi
    say "PASS $_what; $(count_files) files match staged, invariants unchanged"
}

save_previous() { # live src mode owner group base validator
    _idx=$((_idx + 1))
    if [ -e "$1" ]; then
        _saved=$((_saved + 1))
        _copy=$(printf '%02d' "$_idx")-$(basename "$1")
        cp -p "$1" "$ROOT/previous/$_copy" || { err "cannot copy $1"; return; }
        echo "$1 $(statof "$1") $_copy" >>"$ROOT/previous/index"
        PREV_JSON="${PREV_JSON:+$PREV_JSON, }$(js "$1"): $(statjson "$1" | sed 's/}$//'), \"copy\": $(js "$_copy")}"
    else
        echo "$1 -" >>"$ROOT/previous/index"
        PREV_JSON="${PREV_JSON:+$PREV_JSON, }$(js "$1"): null"
    fi
    _dir=$(dirname "$1")
    while [ ! -e "$_dir" ]; do
        echo "$_dir" >>"$ROOT/previous/created_dirs.tmp"
        _dir=$(dirname "$_dir")
    done
}

install_file() { # live src mode owner group base validator
    if [ "$2" = - ]; then
        rm "$1" || { err "cannot remove $1"; return; }
        echo "removed $1"
        return 0
    fi
    put "$ROOT/$2" "$1" "$3" "$4" "$5" || { err "cannot install $1"; return; }
    echo "installed $1 ($3 $4:$5)"
}

rec_sysctl() { # key value
    _cur=$(sysctl_get "$1") || { err "unknown sysctl key: $1"; return; }
    echo "$1 $_cur" >>"$ROOT/previous/sysctl"
    SC_JSON="${SC_JSON:+$SC_JSON, }$(js "$1"): $(js "$_cur")"
}

install_all() {
    while IFS= read -r _dir; do
        [ -n "$_dir" ] || continue
        mkdir -m 755 "$_dir" && chmod 755 "$_dir" || { err "cannot create $_dir"; return; }
        echo "created $_dir"
    done <"$ROOT/previous/created_dirs"
    for _u in $DISABLE; do
        _out=$(sctl disable "$_u" 2>&1 </dev/null) || { err "command failed: systemctl disable $_u: $_out"; return; }
        echo "disabled $_u"
    done
    each_file install_file || return
    each_sysctl set_sysctl || return
    for _u in $ENABLE; do
        _out=$(sctl enable "$_u" 2>&1 </dev/null) || { err "command failed: systemctl enable $_u: $_out"; return; }
        echo "enabled $_u"
    done
    _out=$(reload 2>&1) || { err "reload failed: $_out"; return; }
    echo 'ran reload()'
    verify
}

apply() {
    [ ! -e "$ROOT/before.json" ] || { err "transaction already used (before.json exists): stage a new one"; return; }
    preflight
    [ -z "$PROBLEMS" ] || { err "$PROBLEMS"; return; }
    [ -z "$AFTER" ] || register || return
    mkdir -m 700 "$ROOT/previous" || { err "cannot create $ROOT/previous"; return; }
    : >"$ROOT/previous/index"
    : >"$ROOT/previous/created_dirs.tmp"
    _idx=0 _saved=0
    PREV_JSON=
    each_file save_previous || return
    echo "saved originals in $ROOT/previous: $_saved copied, $((_idx - _saved)) new"
    # A parent sorts before its subdirectories: create in this order.
    sort -u "$ROOT/previous/created_dirs.tmp" >"$ROOT/previous/created_dirs"
    rm -f "$ROOT/previous/created_dirs.tmp"
    _dirs=
    while IFS= read -r _dir; do
        _dirs=${_dirs:+$_dirs, }$(js "$_dir")
    done <"$ROOT/previous/created_dirs"
    : >"$ROOT/previous/enablement"
    _en_json=
    for _u in $ENABLE $DISABLE; do
        _st=$(enablement "$_u")
        echo "$_u $_st" >>"$ROOT/previous/enablement"
        _en_json="${_en_json:+$_en_json, }$(js "$_u"): $(js "$_st")"
    done
    : >"$ROOT/previous/sysctl"
    SC_JSON=
    each_sysctl rec_sysctl || return
    invariants >"$ROOT/invariants.before"
    boot_id >"$ROOT/boot_id"
    save before.json "{\"at\": $(js "$(now)"), \"previous\": {$PREV_JSON}, \"created_dirs\": [$_dirs], \"enablement\": {$_en_json}, \"sysctl\": {$SC_JSON}, \"boot_id\": $(js "$(cat "$ROOT/boot_id")")}" || return
    # The dead-man's switch goes in before the first write.
    if ! arm "$ROLLBACK_AFTER" 0; then
        _e=$ERR
        rm -rf "$ROOT/previous" "$ROOT/before.json" "$ROOT/invariants.before" "$ROOT/boot_id"
        err "$_e"
        return
    fi
    timer_rec
    echo "armed $(timer_name): rollback at $TIMER_AT"
    # And its boot-time half, which a reboot does not clear. Everything it
    # needs (the hook, this script, the originals) must survive a crash that
    # the first write causes: hence the sync.
    if ! { { [ "$ON_BOOT" = off ] || boot_install; } && { sync || err 'sync failed'; }; }; then
        _e=$ERR
        disarm
        boot_remove
        rm -rf "$ROOT/previous" "$ROOT/before.json" "$ROOT/invariants.before" "$ROOT/boot_id" \
            "$ROOT/timer.id" "$ROOT/timer.json"
        err "$_e"
        return
    fi
    if [ "$ON_BOOT" != off ]; then echo "boot hook installed: $BOOT_FILE (ON_BOOT=$ON_BOOT)"; fi
    if ! install_all; then
        _e=$ERR
        say "FAIL apply: $_e; rolling back now" >&2
        rollback || return
        err "$_e"
        return
    fi
    pending_steps
    say "Applied at $(now); automatic rollback at $TIMER_AT (${ROLLBACK_AFTER}s after arming) unless accepted ($(timer_name))"
}

# True while a detached apply has started and not yet written apply.exit: its
# unit with systemd, the shell in apply.pid without.
apply_running() {
    [ -e "$ROOT/apply.log" ] && [ ! -e "$ROOT/apply.exit" ] || return 1
    if [ "$SUP" = systemd ]; then
        [ "$(sctl is-active "$(basename "$ROOT")-apply.service" 2>/dev/null)" = active ]
    else
        running_as "$(cat "$ROOT/apply.pid" 2>/dev/null)" detached-apply
    fi
}

# --apply-detached: run --apply where a lost session cannot stop it, wait for
# it, and end with its output and exit status. The detached shell writes
# apply.exit last, renamed into place so that it is never read half-written.
apply_detached() {
    [ ! -e "$ROOT/before.json" ] || { err 'transaction already used (before.json exists): stage a new one'; return; }
    # noclobber: the first follower creates apply.log, a second one stops here.
    (set -C && : >"$ROOT/apply.log") 2>/dev/null ||
        { err "apply already started: see $ROOT/apply.log and --status"; return; }
    _unit=$(basename "$ROOT")-apply
    # shellcheck disable=SC2016 # expanded by the detached shell
    _run='sh "$1" --apply >>"$2" 2>&1; echo $? >"$3.tmp" && mv -f "$3.tmp" "$3"'
    if [ "$SUP" = systemd ]; then
        _out=$(srun --unit="$_unit" --collect --quiet /bin/sh -c "$_run" detached-apply \
            "$SCRIPT" "$ROOT/apply.log" "$ROOT/apply.exit" 2>&1) ||
            { rm -f "$ROOT/apply.log"; err "command failed: systemd-run: $_out"; return; }
        _shown=$_unit.service
    else
        # As for the sleep timer: SIGHUP ignored, the flock's fd 9 closed.
        sh -c "trap '' HUP; $_run" detached-apply "$SCRIPT" "$ROOT/apply.log" "$ROOT/apply.exit" \
            </dev/null >/dev/null 2>&1 9<&- &
        echo $! >"$ROOT/apply.pid"
        _shown="PID $!"
    fi
    echo "Apply detached as $_shown; output in $ROOT/apply.log"
    until [ -e "$ROOT/apply.exit" ]; do
        if ! apply_running && [ ! -e "$ROOT/apply.exit" ]; then
            follow_steps
            err "apply ended without a result: see $ROOT/apply.log and --status"
            return
        fi
        sleep 1
    done
    cat "$ROOT/apply.log"
    _code=$(cat "$ROOT/apply.exit")
    case $_code in '' | *[!0-9]*) _code=1 ;; esac
    exit "$_code"
}

extend() {
    _secs=${ARG:-$ROLLBACK_AFTER}
    case $_secs in
        '' | 0* | *[!0-9]*) err "seconds must be a positive integer: $_secs"; return ;;
    esac
    [ -f "$ROOT/before.json" ] || { err 'before.json missing: this transaction was never applied'; return; }
    [ ! -e "$ROOT/ACCEPTED.json" ] || { err 'accepted: no rollback to extend'; return; }
    [ ! -e "$ROOT/ROLLED_BACK.json" ] || { err 'already rolled back: stage a new transaction'; return; }
    timer_rec
    _old=$TIMER_ID
    timer_active "$_old" || { err 'no armed rollback timer: it fired or was cancelled'; return; }
    # The new timer goes in before the old one is stopped: no unarmed gap.
    # Should the old one fire meanwhile, it waits for this lock and then finds
    # its generation replaced.
    arm "$_secs" $((TIMER_GEN + 1)) || return
    if ! disarm "$_old"; then
        [ "$SUP" != systemd ] || _old=$_old.timer
        note "warning: previous timer still active, it will do nothing: $_old"
    fi
    # In a chain, the last transaction gives them.
    [ -n "${STAGED_CHANGE_CHAINED:-}" ] || pending_steps
    timer_rec
    say "PASS extended: automatic rollback at $TIMER_AT unless accepted ($(timer_name))"
}

accept() { # [by: user (default) or expiry]
    [ ! -e "$ROOT/ROLLED_BACK.json" ] || { err 'already rolled back: stage a new transaction'; return; }
    [ -z "$AFTER" ] || [ -e "$AFTER/ACCEPTED.json" ] || { err "AFTER not accepted: $AFTER"; return; }
    verify || return
    # The marker goes first: a timer firing between these steps then refuses.
    save ACCEPTED.json "{\"at\": $(js "$(now)"), \"transaction\": $(js "$ROOT"), \"by\": $(js "${1:-user}")}" || return
    disarm || return
    boot_remove || return
    echo "rollback copy kept: $ROOT"
    prune_steps
    say 'PASS accepted; timed rollback cancelled'
}

prev_of() { # live -> P_SHA (- when absent) P_MODE P_OWNER P_GROUP P_COPY
    while read -r _l _s _m _o _g _c; do
        if [ "$_l" = "$1" ]; then
            P_SHA=$_s P_MODE=${_m:-} P_OWNER=${_o:-} P_GROUP=${_g:-} P_COPY=${_c:-}
            return 0
        fi
    done <"$ROOT/previous/index"
    err "not in previous/index: $1"
}

rb_check() { # live src ...
    prev_of "$1" || return
    _cur=-
    if [ -f "$1" ]; then
        _cur=$(sha "$1")
    elif [ -e "$1" ] || [ -L "$1" ]; then
        _cur='not a file'
    fi
    [ "$_cur" = "$(staged_sha "$2")" ] || [ "$_cur" = "$P_SHA" ] ||
        err "changed outside this transaction, nothing restored: $1"
}

rb_restore() { # live src ...
    prev_of "$1" || return
    if [ "$P_SHA" = - ]; then
        [ -e "$1" ] || [ -L "$1" ] || return 0
        rm -f "$1" || { err "cannot remove $1"; return; }
        note "removed $1 (new in this transaction)"
    else
        [ "$(sha "$ROOT/previous/$P_COPY")" = "$P_SHA" ] ||
            { err "saved copy damaged, not restored: $1 (previous/$P_COPY)"; return; }
        put "$ROOT/previous/$P_COPY" "$1" "$P_MODE" "$P_OWNER" "$P_GROUP" || { err "cannot restore $1"; return; }
        note "restored $1 ($P_MODE $P_OWNER:$P_GROUP)"
    fi
}

# Collects a failed rollback step for the FAIL line and ROLLED_BACK.json.
rb_error() {
    RB_ERRORS=${RB_ERRORS:+$RB_ERRORS; }$*
    RB_JSON="${RB_JSON:+$RB_JSON, }$(js "$*")"
}

rb_file() { # live src ...; always succeeds, so that each_file goes on
    rb_restore "$@" || { rb_error "$ERR"; RB_KEPT=1; }
    return 0
}

# Restores the recorded is-enabled state of the units given.
rb_enablement() { # unit ...
    for _u in "$@"; do
        _st=
        while read -r _unit _state; do
            [ "$_unit" != "$_u" ] || _st=$_state
        done <"$ROOT/previous/enablement"
        [ "$(enablement "$_u")" != "$_st" ] || continue
        if [ "$_st" = enabled ]; then _verb=enable; else _verb=disable; fi
        _out=$(sctl "$_verb" "$_u" 2>&1 </dev/null) || { rb_error "command failed: systemctl $_verb $_u: $_out"; continue; }
        note "${_verb}d $_u"
    done
}

rollback() {
    # The session it runs in may be the one its reload cuts: go on without it.
    # Commands started from here inherit this.
    trap '' HUP
    [ ! -e "$ROOT/ACCEPTED.json" ] ||
        { err 'accepted transaction: delete ACCEPTED.json only after deciding to roll back an accepted change'; return; }
    if [ -e "$ROOT/ROLLED_BACK.json" ]; then
        disarm || return
        boot_remove || return
        prune_steps 'unless retrying, remove the staging directory'
        say 'PASS already rolled back'
        return 0
    fi
    [ -f "$ROOT/before.json" ] || { err 'before.json missing: this transaction was never applied'; return; }
    RB_ERRORS='' RB_JSON='' RB_KEPT=''
    # Dependents first, newest first, while this timer still covers the change.
    # One whose files are back is out of the way even if its rollback failed.
    _deps=
    if [ -f "$ROOT/dependents" ]; then
        while IFS= read -r _d; do _deps=$_d$NL$_deps; done <"$ROOT/dependents"
    fi
    while IFS= read -r _d; do
        [ -n "$_d" ] && [ -f "$_d/before.json" ] || continue
        run_tx "$_d" --rollback && continue
        [ -e "$_d/ROLLED_BACK.json" ] ||
            { err "dependent not rolled back, nothing restored here: $_d"; return; }
        rb_error "dependent rolled back with errors: $_d"
    done <<EOF
$_deps
EOF
    # The timer stays armed until the files are back: should this rollback die
    # or fail, the timer runs it again. They cannot race: a timer that fires
    # meanwhile waits for the lock, then finds ROLLED_BACK.json.
    # Restore only what this transaction wrote: a third version is someone's
    # manual fix, and overwriting it would be worse than leaving it.
    each_file rb_check || return
    # From here every step runs whatever the others do: a sysctl key that is
    # gone or a failing restart must not keep the files from being restored.
    # The inverse order of apply: ENABLE while the unit files are still there
    # to disable, then sysctl, the files, and DISABLE once its files are back.
    # shellcheck disable=SC2086 # a list of units
    rb_enablement $ENABLE
    while read -r _key _value; do
        [ -z "$_key" ] || set_sysctl "$_key" "$_value" || rb_error "$ERR"
    done <"$ROOT/previous/sysctl"
    each_file rb_file
    # shellcheck disable=SC2086
    rb_enablement $DISABLE
    while IFS= read -r _dir; do
        [ -n "$_dir" ] || continue
        if rmdir "$_dir" 2>/dev/null; then note "removed $_dir"; fi # not empty: something else uses it now
    done <<EOF
$(sort -r "$ROOT/previous/created_dirs")
EOF
    if _out=$(rollback_reload 2>&1); then
        note 'ran rollback_reload()'
    else
        rb_error "reload failed: $_out"
    fi
    wait_units || rb_error "$ERR"
    _diff=$(invariant_changes)
    # Still pending: the timer, the boot hook or a new --rollback retries.
    [ -z "$RB_KEPT" ] || { err "not every file restored: $RB_ERRORS"; return; }
    _list=$(printf '%s' "$_diff" | sed 's/[^,][^,]*/"&"/g; s/" */"/g')
    save ROLLED_BACK.json "{\"at\": $(js "$(now)"), \"files_restored\": true, \"invariants_differ\": [$_list], \"errors\": [$RB_JSON]}" || return
    disarm || rb_error "$ERR"
    boot_remove || rb_error "$ERR"
    [ -z "$_diff" ] || rb_error "invariants differ from before: $_diff"
    [ -z "$RB_ERRORS" ] || { err "files restored, but $RB_ERRORS"; return; }
    # A failed apply ends on its FAIL line, which says why.
    [ "$MODE" = --apply ] || prune_steps 'unless retrying, remove the staging directory'
    say 'PASS rolled back; original files restored, invariants match'
}

settled() { # [dir]; prints the marker that ended the transaction
    for _m in ACCEPTED.json ROLLED_BACK.json; do
        [ ! -e "${1:-$ROOT}/$_m" ] || { echo "$_m"; return 0; }
    done
    return 1
}

expire() {
    timer_rec
    if [ "${ARG:-$TIMER_GEN}" != "$TIMER_GEN" ]; then
        say 'PASS expired: nothing to do, a later timer replaced this one'
        return 0
    fi
    if _s=$(settled); then
        boot_remove || return
        say "PASS expired: nothing to do, $_s exists"
        return 0
    fi
    [ "$ON_EXPIRY" = verify ] || { rollback; return; }
    accept expiry && return 0
    _e=$ERR
    say "FAIL expire: verify failed: $_e; rolling back now" >&2
    rollback || return
    err "verify failed at expiry, rolled back: $_e"
}

boot() {
    [ "$ON_BOOT" != off ] || { err 'ON_BOOT is off: no boot handling for this transaction'; return; }
    [ -f "$ROOT/before.json" ] || { err 'before.json missing: this transaction was never applied'; return; }
    if _s=$(settled); then
        boot_remove || return
        say "PASS boot: nothing pending, $_s exists; boot hook removed"
        return 0
    fi
    _last=$(cat "$ROOT/boot_id.rearmed" 2>/dev/null || cat "$ROOT/boot_id" 2>/dev/null)
    if [ "$_last" = "$(boot_id)" ]; then
        say 'PASS boot: no reboot since the window was armed'
        return 0
    fi
    if [ "$ON_BOOT" = rearm ] && [ ! -e "$ROOT/boot.json" ]; then
        boot_id >"$ROOT/boot_id.rearmed"
        save boot.json "{\"at\": $(js "$(now)"), \"boot_id\": $(js "$(boot_id)")}" || return
        timer_rec
        arm "$ROLLBACK_AFTER" $((TIMER_GEN + 1)) || return
        timer_rec
        say "PASS boot: re-armed after reboot; automatic rollback at $TIMER_AT unless accepted ($(timer_name))"
        return 0
    fi
    rollback
}

status() {
    _markers=
    for _m in before.json verified.json ACCEPTED.json ROLLED_BACK.json; do
        [ ! -e "$ROOT/$_m" ] || _markers=${_markers:+$_markers, }\"$_m\"
    done
    _active=false _at=null
    timer_rec
    if timer_active "$TIMER_ID"; then _active=true _at=$(js "$TIMER_AT"); fi
    _hook=false
    boot_paths
    if [ -L "$BOOT_LINK" ] || [ -e "$BOOT_LINK" ]; then _hook=true; fi
    _running=false _exit=null
    if apply_running; then _running=true; fi
    [ ! -e "$ROOT/apply.exit" ] || _exit=$(cat "$ROOT/apply.exit")
    case $_exit in '' | *[!0-9]*) _exit=null ;; esac
    _after=null _deps=
    [ -z "$AFTER" ] || _after=$(js "$AFTER")
    if [ -f "$ROOT/dependents" ]; then
        while IFS= read -r _d; do _deps=${_deps:+$_deps, }$(js "$_d"); done <"$ROOT/dependents"
    fi
    describe
    say "PASS status: {\"transaction\": $(js "$ROOT"), \"markers\": [$_markers], \"timer_active\": $_active, \"rollback_at\": $_at, \"boot_hook\": $_hook, \"apply_running\": $_running, \"apply_exit\": $_exit, \"after\": $_after, \"dependents\": [$_deps]}"
}

# The value of string key $2 in JSON marker $1.
json_str() {
    sed -n "s/.*\"$2\": \"\([^\"]*\)\".*/\\1/p" "$ROOT/$1" | head -n 1
}

# --status in words, then the next steps for that state; uses status()'s
# variables.
describe() {
    if [ -e "$ROOT/ROLLED_BACK.json" ]; then
        _phase="rolled back at $(json_str ROLLED_BACK.json at)"
        ! grep -q '"errors": \["' "$ROOT/ROLLED_BACK.json" || _phase="$_phase, with errors: see ROLLED_BACK.json"
    elif [ -e "$ROOT/ACCEPTED.json" ]; then
        _phase="accepted at $(json_str ACCEPTED.json at) by $(json_str ACCEPTED.json by)"
    elif [ -e "$ROOT/before.json" ]; then
        _phase='applied, waiting for accept or rollback'
        [ ! -e "$ROOT/verified.json" ] || _phase="$_phase; last verified at $(json_str verified.json at)"
    elif [ "$_running" = true ]; then
        _phase='apply running'
    elif [ "$_exit" != null ]; then
        _phase="not applied: the apply exited $_exit before any change"
    else
        _phase='not applied'
    fi
    _rb='no timer armed'
    [ "$_active" != true ] || _rb="at $TIMER_AT ($(timer_name))"
    _hk=none
    [ "$_hook" != true ] || _hk=installed
    printf '%-13s%s\n' transaction: "$ROOT" state: "$_phase" rollback: "$_rb" 'boot hook:' "$_hk"
    [ -z "$AFTER" ] || printf '%-13s%s\n' after: "$AFTER"
    if [ -f "$ROOT/dependents" ]; then
        while IFS= read -r _d; do printf '%-13s%s\n' dependent: "$_d"; done <"$ROOT/dependents"
    fi
    if [ -e "$ROOT/ROLLED_BACK.json" ]; then
        prune_steps 'unless retrying, remove the staging directory'
    elif [ -e "$ROOT/ACCEPTED.json" ]; then
        prune_steps
    elif [ -e "$ROOT/before.json" ]; then
        pending_steps
    elif [ "$_running" = true ] || [ "$_exit" != null ]; then
        next_steps 'read its output' "$(as_root)cat $(shq "$ROOT/apply.log")"
    fi
}

guard() {
    # Once applied, the transaction is bound to this host by before.json: a
    # change of the hostname must not lock out its own rollback.
    [ "$(uname -n)" = "$HOST" ] || [ -f "$ROOT/before.json" ] ||
        { err "wrong host: $(uname -n), expected $HOST"; return; }
    case $SUPERVISOR in
        systemd | none) SUP=$SUPERVISOR ;;
        auto) if [ -d /run/systemd/system ]; then SUP=systemd; else SUP=none; fi ;;
        *) err "SUPERVISOR must be systemd, none or auto"; return ;;
    esac
    case $BOOT_HOOK in
        systemd | rc.d | local.d) HOOK=$BOOT_HOOK ;;
        auto)
            if [ "$SUP" = systemd ]; then
                HOOK=systemd
            elif [ -f "$INIT_DIR/rc.common" ]; then
                HOOK=rc.d
            elif [ -d "$INIT_DIR/local.d" ]; then
                HOOK=local.d
            else
                HOOK=none
            fi
            ;;
        *) err 'BOOT_HOOK must be systemd, rc.d, local.d or auto'; return ;;
    esac
    case ${AFTER:+$AFTER/} in
        '' | "$BACKUP_BASE"/?*) ;;
        *) err "AFTER must be another transaction directory under $BACKUP_BASE"; return ;;
    esac
    case $AFTER/ in
        "$ROOT"/) err "AFTER must be another transaction directory under $BACKUP_BASE"; return ;;
    esac
    ME=$(id -un)
    case $SCOPE in
        system) ;;
        user) [ "$(id -u)" != 0 ] || { err "user scope runs as the files' owner, not root"; return; } ;;
        *) err 'SCOPE must be system or user'; return ;;
    esac
    case $ON_EXPIRY in rollback | verify) ;; *) err 'ON_EXPIRY must be rollback or verify'; return ;; esac
    case $ON_BOOT in rollback | rearm | off) ;; *) err 'ON_BOOT must be rollback, rearm or off'; return ;; esac
    case $MODE in --check | --diff) return 0 ;; esac
    [ "$SCOPE" != system ] || [ "$REQUIRE_ROOT" != 1 ] || [ "$(id -u)" = 0 ] || { err 'run as root'; return; }
    case $ROOT/ in
        "$BACKUP_BASE"/?*) ;;
        *) err "run from a mode-0700 transaction directory under $BACKUP_BASE"; return ;;
    esac
    case $(metaof "$ROOT") in
        ?[0-7]00' '*) ;;
        *) err "run from a mode-0700 transaction directory under $BACKUP_BASE"; return ;;
    esac
}

case $MODE:$# in
    --check:1 | --apply:1 | --verify:1 | --accept:1 | --rollback:1 | --status:1 | --boot:1 | --extend:[12] | --expire:[12]) FN=${MODE#--} ;;
    --diff:1) FN=show_diff ;;
    --apply-detached:1) FN=apply_detached ;;
    *)
        sed -n '2,/^set -u/p' "$0" | sed '$d; s/^# \{0,1\}//' >&2
        exit 2
        ;;
esac
umask 077
# The read-only modes and the --apply-detached follower take no lock: the
# detached --apply takes it.
case $MODE in --check | --diff | --status | --apply-detached) NOLOCK=1 ;; *) NOLOCK= ;; esac
if guard && chain_first && { [ -n "$NOLOCK" ] || lock; } && "$FN"; then
    notify
    exit 0
fi
say "FAIL ${MODE#--}: $ERR"
notify
exit 1
