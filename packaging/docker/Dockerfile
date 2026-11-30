# syntax=docker/dockerfile:1
# PS2 Servers Core: every server mode, no desktop. Build from the repository root.
FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/NathanNeurotic/PS2-Servers"
# lz4 is the only optional runtime package Core uses (ZSO images).
RUN pip install --no-cache-dir lz4==4.4.5
WORKDIR /app
COPY ps2servers.py LICENSE NOTICE.md THIRD_PARTY_NOTICES.md ./
COPY launcher/ launcher/
COPY udpfs_server/ udpfs_server/
COPY udpbd_server/ udpbd_server/
COPY smbv1_server/ smbv1_server/
COPY smb2_server/ smb2_server/
COPY http_server/ http_server/
COPY nfs4_server/ nfs4_server/
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp
USER 65532:65532
VOLUME ["/games"]
EXPOSE 62966/udp 62967/udp
ENTRYPOINT ["python", "/app/ps2servers.py", "serve"]
CMD ["udpfs", "--root-dir", "/games", "--data-port", "62967"]
