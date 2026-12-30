FROM debian:12@sha256:b67460dbc208490b4a9bc304fbf64bdbba683ac535343686e2fe5639eeffd9e6 AS tools
ARG TARGETARCH
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends ca-certificates curl gcc libc6-dev >/dev/null
COPY udpload.c /tmp/udpload.c
RUN mkdir /tools && gcc -O2 -Wall -Werror -o /tools/udpload /tmp/udpload.c
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) hemo=x64; \
        frp_sum=9fdf16309634dcee8ef9158de71384a923b7d0ddaa9a20bce86bcbab4d79a32e; \
        hemo_sum=e062238cf6d55fc50b924de373d64bd6678132e3e90bbb131f6b3df105321cda; \
        oha_sum=85c6eb98066b8c8bd513b2dd96fafd8f9863249ea653606bae1ca2e3a75c43d2 ;; \
      arm64) hemo=arm64; \
        frp_sum=c90ec4f6d315ec016f238b30057bf1040346b3d6105ac1e09e4ac350a9cd2efa; \
        hemo_sum=7152d2f899b0b4c4a0289fdd897ad6896d61da068eab3f48c8f15dad43dbef84; \
        oha_sum=0b360c858f6277a5fca691d38adbd2dbc8c344d049ddf1a12fee8a762351ea24 ;; \
    esac; \
    get() { curl -fsSL -o "$1" "https://github.com/$2"; echo "$3  $1" | sha256sum -c -; }; \
    cd /tmp; \
    get frp.tar.gz "fatedier/frp/releases/download/v0.73.0/frp_0.73.0_linux_$TARGETARCH.tar.gz" $frp_sum; \
    get hemo.tar.gz "KartikLabhshetwar/hemo/releases/download/v0.2.0/hemo-linux-$hemo.tar.gz" $hemo_sum; \
    get oha "hatoo/oha/releases/download/v1.17.0/oha-linux-$TARGETARCH" $oha_sum; \
    mkdir frp hemo; tar -xzf frp.tar.gz -C frp --strip-components=1; tar -xzf hemo.tar.gz -C hemo; \
    install frp/frps frp/frpc oha "$(find hemo -type f -name hemo)" /tools/

FROM debian:12@sha256:b67460dbc208490b4a9bc304fbf64bdbba683ac535343686e2fe5639eeffd9e6
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends curl iproute2 nginx-light openssl procps python3 >/dev/null \
 && rm -rf /var/lib/apt/lists/*
COPY --from=tools /tools /tools
