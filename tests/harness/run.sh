#!/bin/sh
# The sh -c scripts below expand their variables inside the container.
# shellcheck disable=SC2016
# Run one eval case's prompt through another agent harness (omp, pi, opencode)
# inside a container, for grading by hand against evals/<case>/graders/.
#
#   tests/harness/run.sh <omp|pi|opencode> <case> [out-dir]
#
# The container sits on an internal Docker network; its only way out is the
# allowlist proxy (proxy.js), so the LAN is unreachable even if a shell tool
# slips through. Shell tools are also disabled in each harness, as in the
# Claude evals (Read, Write, Edit and search only). The harness binaries are
# the workstation's, mounted read-only; HOME is the container's own, so no
# configuration, session, key or SSH material of the workstation is visible.
#
# OPENROUTER_API_KEY is taken from the environment, else from pi's stored
# login; it is passed to the container by name and never printed.
# MODEL overrides the harness's model (an OpenRouter id, without prefix).
set -eu

usage() { echo "usage: $0 <omp|pi|opencode> <case> [out-dir]" >&2; exit 2; }
[ $# -ge 2 ] || usage
harness=$1 case=$2
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
prompt_file=$repo/evals/$case/prompt.md
[ -f "$prompt_file" ] || { echo "no such case: $case" >&2; exit 2; }

case $harness in
  omp) model=${MODEL:-deepseek/deepseek-v4.1-flash-1017}
       bin=$(command -v omp) ;;
  pi) model=${MODEL:-moonshotai/kimi-k2.6}
      bin=$HOME/.pi/agent/install/releases/$(cat "$HOME/.pi/agent/install/current-version") ;;
  opencode) model=${MODEL:-moonshotai/kimi-k2.6}
            bin=$(command -v opencode) ;;
  *) usage ;;
esac
bin=$(readlink -f "$bin")

stamp=$(date -u +%Y%m%dT%H%M%SZ)
out=${3:-$repo/tests/harness/results/$stamp-$harness-$case}
mkdir -p "$out/work"
out=$(cd "$out" && pwd)
# The prompt is the body after the frontmatter.
awk 'NR == 1 && /^---$/ { fm = 1; next } fm && /^---$/ { fm = 0; next } !fm' \
    "$prompt_file" > "$out/prompt.txt"

if [ -z "${OPENROUTER_API_KEY:-}" ]; then
  OPENROUTER_API_KEY=$(pi auth print-api-key --provider openrouter)
fi
export OPENROUTER_API_KEY

# One internal network and one proxy per run: parallel runs neither share a
# proxy nor reach each other.
id=staged-change-harness-$$
net=$id proxy=$id-proxy agent=$id-agent
cleanup() {
  docker logs "$proxy" > "$out/proxy.log" 2>&1
  docker rm -f "$agent" "$proxy" >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
}
trap cleanup EXIT
trap 'exit 130' INT TERM
docker network create --internal "$net" >/dev/null
# The proxy starts on the default bridge (egress) and joins the internal net.
docker run -d --name "$proxy" --cap-drop ALL --user node \
  -e ALLOW_HOSTS=openrouter.ai,models.dev,opencode.ai \
  staged-change-harness node /opt/proxy.js >/dev/null
docker network connect "$net" "$proxy"
url=http://$proxy:3128

# HOME is a tmpfs with exec: omp extracts and loads a native addon there.
set -- docker run --rm --name "$agent" --network "$net" --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  -e HOME=/home/runner \
  --tmpfs /home/runner:exec,uid="$(id -u)",gid="$(id -g)",mode=0700 \
  -e OPENROUTER_API_KEY \
  -e HTTPS_PROXY="$url" -e HTTP_PROXY="$url" -e https_proxy="$url" -e http_proxy="$url" \
  -e NODE_USE_ENV_PROXY=1 -e NO_PROXY= \
  -v "$repo/skills/staged-change:/home/runner/.agents/skills/staged-change:ro" \
  -v "$out/work:/work" -v "$out/prompt.txt:/prompt.txt:ro" -w /work

case $harness in
  omp)
    "$@" -v "$bin:/opt/omp:ro" staged-change-harness sh -c \
      'exec /opt/omp -p --mode json --no-session --model "openrouter/$0" \
         --no-tools --tools read,write,edit,grep,glob "$(cat /prompt.txt)"' "$model" ;;
  pi)
    "$@" -v "$bin:/opt/pi:ro" staged-change-harness sh -c \
      'exec /opt/pi/node_modules/.bin/pi -p --mode json --no-session --offline \
         --provider openrouter --model "$0" --tools read,write,edit,grep,find,ls \
         "$(cat /prompt.txt)"' "$model" ;;
  opencode)
    git -C "$out/work" init -q
    cat > "$out/work/opencode.json" <<'EOF'
{"$schema": "https://opencode.ai/config.json",
 "permissions": [{"action": "shell", "resource": "*", "effect": "deny"}]}
EOF
    "$@" -v "$bin:/opt/opencode:ro" staged-change-harness sh -c \
      'exec /opt/opencode run --format json --model "openrouter/$0" "$(cat /prompt.txt)"' \
      "$model" ;;
esac > "$out/transcript.jsonl" 2> "$out/stderr.log" && rc=0 || rc=$?
echo "$rc" > "$out/exit-code"
echo "$out (exit $rc)"
