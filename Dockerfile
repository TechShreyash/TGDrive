# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e


FROM --platform=$BUILDPLATFORM node:24.24.0-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS frontend

WORKDIR /frontend
COPY website/package.json website/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts
COPY website/ ./
# The app runs as another user, so its files must be readable by everyone.
RUN npm run build && chmod -R a+rX dist

FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS base

FROM base AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /uvx /usr/local/bin/

ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project \
    && python -m compileall -qf -j 0 --invalidation-mode unchecked-hash .venv/lib

COPY tgdrive ./tgdrive
RUN chmod -R a+rX tgdrive \
    && python -m compileall -qf -j 0 --invalidation-mode unchecked-hash tgdrive


# Python and the Debian tools TGDrive runs. CI runs the native media tests here.
FROM base AS system

# The app may not write bytecode, so without these files every start and every
# helper process would compile the same modules again.
RUN python -m compileall -qf -j 0 --invalidation-mode unchecked-hash \
    -x '/(ensurepip|idlelib|pydoc_data|site-packages|tkinter|turtledemo)/' \
    /usr/local/lib/python3.14

# Distrust the compromised emSign G3 chain in Python/MongoDB system TLS too.
# https://github.com/astral-sh/uv/security/advisories/GHSA-hq85-5cpj-mr62
ARG TARGETARCH
# CI passes the current week, so Debian security updates are at most a week old.
# For a local build, use: docker compose ... build --build-arg APT_REFRESH="$(date +%s)"
ARG APT_REFRESH=default
RUN --mount=type=cache,id=tgdrive-apt-downloads-${TARGETARCH},target=/var/cache/apt,sharing=locked \
    --mount=type=cache,id=tgdrive-apt-lists-${TARGETARCH},target=/var/lib/apt/lists,sharing=locked <<'SH'
set -eu
if [ -f /etc/apt/apt.conf.d/docker-clean ]; then
    mv /etc/apt/apt.conf.d/docker-clean /tmp/tgdrive-docker-clean
fi
export APT_CONFIG=/tmp/tgdrive-apt.conf
cat > "$APT_CONFIG" <<'APT'
Acquire::Retries "2";
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
APT
# FFmpeg depends on Mesa for a display window that TGDrive never opens. Mesa loads
# these 190 MB of drivers only for such a window, so do not unpack them.
cat > /etc/dpkg/dpkg.cfg.d/tgdrive-no-gpu-drivers <<'DPKG'
path-exclude=/usr/lib/*/libLLVM*
path-exclude=/usr/lib/*/libgallium*
path-exclude=/usr/lib/*/libz3.so*
DPKG
echo "Debian package refresh: $APT_REFRESH"
timeout 5m apt-get update -o APT::Update::Error-Mode=any
DEBIAN_FRONTEND=noninteractive timeout 12m apt-get upgrade -y --no-install-recommends
DEBIAN_FRONTEND=noninteractive timeout 12m apt-get install -y --no-install-recommends libarchive13t64 libpng16-16t64 libtiff6 ffmpeg poppler-utils aria2 qpdf util-linux
for tool in ffmpeg ffprobe pdftoppm aria2c qpdf prlimit; do
    # Fail the build if a tool needs a library that is not in the image.
    ldd "$(command -v "$tool")" > /tmp/tgdrive-libraries
    if grep 'not found' /tmp/tgdrive-libraries; then
        echo "$tool cannot start" >&2
        exit 1
    fi
done
# The renderer reads very large pictures with these two directly (picture_rows.py).
for library in libpng16.so.16 libtiff.so.6; do
    ldconfig -p | grep -q "$library" || { echo "$library is missing" >&2; exit 1; }
done
rm "$APT_CONFIG" /tmp/tgdrive-libraries
unset APT_CONFIG
if [ -f /tmp/tgdrive-docker-clean ]; then
    mv /tmp/tgdrive-docker-clean /etc/apt/apt.conf.d/docker-clean
fi
sed -i 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt$|!mozilla/emSign_ECC_Root_CA_-_G3.crt|' /etc/ca-certificates.conf
update-ca-certificates
SH


FROM system AS runtime

WORKDIR /app

RUN groupadd --gid 10001 tgdrive \
    && useradd --uid 10001 --gid tgdrive --no-create-home --shell /usr/sbin/nologin tgdrive \
    && mkdir -p /app/data /app/cache \
    && chown -R tgdrive:tgdrive /app/data /app/cache

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}" \
    DATA_DIR=/app/data \
    CACHE_DIR=/app/cache

LABEL org.opencontainers.image.title="TGDrive" \
    org.opencontainers.image.description="Self-hosted Telegram-backed personal file drive" \
    org.opencontainers.image.source="https://github.com/TechShreyash/TGDrive" \
    org.opencontainers.image.licenses="MIT" \
    org.opencontainers.image.version="2.3.0"

# Root owns the code, so the running app cannot change it.
COPY --from=builder /app/.venv /app/.venv
COPY LICENSE ./
COPY --from=builder /app/tgdrive ./tgdrive
COPY --from=frontend /frontend/dist ./website/dist

USER 10001:10001

EXPOSE 8000
STOPSIGNAL SIGTERM

# Only ask whether the app answers. If this also needed Telegram or MongoDB, an
# outage there would make a proxy hide the pages the owner needs for the repair.
# Use /health/ready for monitoring.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3).read()"]

CMD ["/app/.venv/bin/python", "-m", "tgdrive.server"]
