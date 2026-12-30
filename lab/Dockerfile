FROM debian:12@sha256:b67460dbc208490b4a9bc304fbf64bdbba683ac535343686e2fe5639eeffd9e6 AS base
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends ca-certificates curl iproute2 nginx openssl procps python3 >/dev/null \
 && rm -rf /var/lib/apt/lists/*

FROM base AS build
ARG TARGETARCH
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends clang-16 git libc6-dev lld-16 >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/bin/clang-16 /usr/bin/clang \
 && ln -sf /usr/bin/ld.lld-16 /usr/bin/ld.lld
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) name=linux-x86_64; sum=6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b ;; \
      arm64) name=linux-arm64; sum=657610f36a2c0b04148a651f2f1308f58ef304e11f2991a4b7e0ad2207db1bce ;; \
    esac; \
    curl -fsSL -o /tmp/blood.tar.gz "https://github.com/anomalyco/blood/releases/download/v0.0.28/blood-0.0.28-$name.tar.gz"; \
    echo "$sum  /tmp/blood.tar.gz" | sha256sum -c -; \
    mkdir -p /root/.blood/toolchains/v0.0.28 /root/.blood/bin; \
    tar -xzf /tmp/blood.tar.gz -C /root/.blood/toolchains/v0.0.28; \
    ln -s toolchains/v0.0.28 /root/.blood/default; \
    ln -s ../default/blood ../default/blood-dev /root/.blood/bin/; \
    rm /tmp/blood.tar.gz; \
    /root/.blood/bin/blood --version
ENV PATH=/root/.blood/bin:/usr/sbin:/usr/bin:/sbin:/bin BLOOD_CPU=generic

FROM base AS server
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends dbus systemd systemd-sysv >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && systemctl mask systemd-sysctl systemd-modules-load systemd-udevd systemd-resolved systemd-timesyncd getty.target console-getty
CMD ["/bin/sh", "-c", "mount --make-rshared / && exec /sbin/init"]
