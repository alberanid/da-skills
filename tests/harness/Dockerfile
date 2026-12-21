# Runtime for the harness runs: Node for pi and the proxy, git for opencode.
# The harness binaries are bind-mounted from the workstation, so the versions
# under test are the installed ones.
FROM node:24-trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*
COPY proxy.js /opt/proxy.js
