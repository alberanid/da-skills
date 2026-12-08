# The BusyBox contract tests on an OpenWrt root filesystem: its own BusyBox
# build (no stat, no diff, no --list), no systemd. Python is added only to
# run the test harness; deploy.sh never sees it on PATH.
#   docker build -t staged-change-openwrt tests/openwrt
#   docker run --rm -v "$PWD:/src:ro" staged-change-openwrt
ARG RELEASE=24.10
FROM openwrt/rootfs:x86-64-openwrt-${RELEASE}
RUN mkdir -p /var/lock \
    && opkg update \
    && opkg install python3 \
    && rm -rf /var/opkg-lists \
    && echo 'tester:x:1000:1000::/tmp:/bin/sh' >>/etc/passwd \
    && echo 'tester:x:1000:' >>/etc/group
USER tester
WORKDIR /src
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python3", "-m", "unittest", "tests.test_staged_change.BusyBoxTest"]
