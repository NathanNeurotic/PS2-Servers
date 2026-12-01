# syntax=docker/dockerfile:1
# PS2 Servers Core: every Desktop server without the window. Build from the
# repository root: docker build -f packaging/docker/Dockerfile .
FROM python:3.12-slim AS native
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential ca-certificates cmake git libcurl4-openssl-dev && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY build/build_libchdr.py build/build_achievements.py build/build_ra_evaluator.py build/
COPY vendor/retroachievements/ vendor/retroachievements/
COPY native/ra_watch_probe.c native/
# libchdr first: its build empties build/native before staging.
RUN python build/build_libchdr.py && \
    python build/build_achievements.py && \
    python build/build_ra_evaluator.py

FROM python:3.12-slim
ARG VERSION=container
LABEL org.opencontainers.image.source="https://github.com/NathanNeurotic/PS2-Servers" \
      org.opencontainers.image.description="PS2 Servers Core: UDPFS, SMB1/2/3, HTTP, NFS, UDPBD and RetroAchievements" \
      org.opencontainers.image.licenses="AFL-3.0" \
      org.opencontainers.image.version="$VERSION"
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libcurl4 && \
    rm -rf /var/lib/apt/lists/* && \
    pip install --no-cache-dir lz4==4.4.5 && \
    mkdir -p /config /games && chown 65532:65532 /config && chmod 700 /config
WORKDIR /app
COPY ps2servers.py LICENSE NOTICE.md THIRD_PARTY_NOTICES.md ./
COPY launcher/ launcher/
COPY udpfs_server/ udpfs_server/
COPY udpbd_server/ udpbd_server/
COPY smbv1_server/ smbv1_server/
COPY smb2_server/ smb2_server/
COPY http_server/ http_server/
COPY nfs4_server/ nfs4_server/
COPY packaging/docker/entrypoint.py /app/entrypoint.py
COPY --from=native /src/build/native/ build/native/
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PS2SERVERS_NATIVE_LIB_DIR=/app/build/native \
    HOME=/config \
    XDG_CONFIG_HOME=/config \
    SERVERS=udpfs \
    GAMES=/games \
    RO=1
USER 65532:65532
VOLUME ["/games", "/config"]
EXPOSE 62966/udp 62967/udp 48573/udp 1025/tcp 1445/tcp 1100/tcp 2049/tcp 18194/udp
ENTRYPOINT ["python", "/app/entrypoint.py"]
