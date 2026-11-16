# syntax=docker/dockerfile:1.7
# Source of truth: SCRIPTS/githubactions/mediatranscript. Generated copies are overwritten.
# Match the official Fedora 45 base used by core-pre; the application image
# is published as :latest plus its release tag.
ARG BASE_IMAGE=registry.fedoraproject.org/fedora:45@sha256:ea6d638d83c7bf2f4dd082e804c4a125feee764ba82e3e7798148673e445a496
FROM ${BASE_IMAGE}

USER root
RUN dnf install -y --setopt=install_weak_deps=False \
      ffmpeg nodejs npm python3.14 python3.14-devel gcc gcc-c++ make \
    && dnf clean all \
    && rm -rf /var/cache/dnf

WORKDIR /opt/safrano9999/mediatranscript
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && npm cache clean --force

COPY pyproject.toml ./
COPY src ./src
RUN python3.14 -m venv /opt/mediatranscript-venv \
    && /opt/mediatranscript-venv/bin/pip install --no-cache-dir .

COPY tests ./tests
COPY scripts ./scripts
COPY config.sh env.example config.conf_example container.example README.md ./

RUN useradd --create-home --uid 10001 --shell /sbin/nologin mediatranscript \
    && mkdir -p /var/lib/mediatranscript/data /var/lib/mediatranscript/models /var/lib/mediatranscript/sqlite \
    && chown -R mediatranscript:mediatranscript /opt/safrano9999/mediatranscript /var/lib/mediatranscript

ENV PATH=/opt/mediatranscript-venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MEDIATRANSCRIPT_HOST=0.0.0.0 \
    MEDIATRANSCRIPT_PORT=8000 \
    MEDIATRANSCRIPT_DATA_DIR=/var/lib/mediatranscript/data \
    MEDIATRANSCRIPT_MODEL_DIR=/var/lib/mediatranscript/models \
    MEDIATRANSCRIPT_DB_PATH=/var/lib/mediatranscript/sqlite/mediatranscript.db

USER mediatranscript
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["mediatranscript", "serve"]
