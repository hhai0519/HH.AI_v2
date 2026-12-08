# syntax=docker/dockerfile:1
ARG BASE_IMAGE=python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

FROM ${BASE_IMAGE} AS uv-builder
ARG UV_VERSION=0.11.32
COPY pyproject.toml uv.lock /tmp/src/
RUN pip install --no-cache-dir "uv==${UV_VERSION}" \
    && cd /tmp/src \
    && uv export --frozen --no-emit-project --format requirements-txt --output-file /tmp/uv-reqs.txt

FROM ${BASE_IMAGE} AS runtime
ARG NODE_NVMRC_VERSION=24.21.0
ARG NODE_NVMRC_SHA256=fd8e59d5a511510f6a298afb548f18c7d2b1be404d8b4a27d94fbe49f56cb2d6
ARG NODE_LTS_VERSION=26.13.0
ARG NODE_LTS_SHA256=d28a96af6c38596f6d9d97c0ee531c13d238d757742387d1928de822d959e997

LABEL hhai.verify_runner="1" hhai.node_nvmrc="${NODE_NVMRC_VERSION}" hhai.node_lts="${NODE_LTS_VERSION}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git libatomic1 xz-utils \
    && dpkg-query -W -f='${Package}=${Version}\n' | sort > /etc/hhai-image-packages.txt \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    mkdir -p /tmp/node-dl /opt/node-nvmrc /opt/node-lts; \
    cd /tmp/node-dl; \
    curl -fsSLO "https://nodejs.org/dist/v${NODE_NVMRC_VERSION}/node-v${NODE_NVMRC_VERSION}-linux-x64.tar.xz"; \
    echo "${NODE_NVMRC_SHA256}  node-v${NODE_NVMRC_VERSION}-linux-x64.tar.xz" | sha256sum -c -; \
    tar -xJf "node-v${NODE_NVMRC_VERSION}-linux-x64.tar.xz" -C /opt/node-nvmrc --strip-components=1; \
    curl -fsSLO "https://nodejs.org/dist/v${NODE_LTS_VERSION}/node-v${NODE_LTS_VERSION}-linux-x64.tar.xz"; \
    echo "${NODE_LTS_SHA256}  node-v${NODE_LTS_VERSION}-linux-x64.tar.xz" | sha256sum -c -; \
    tar -xJf "node-v${NODE_LTS_VERSION}-linux-x64.tar.xz" -C /opt/node-lts --strip-components=1; \
    /opt/node-nvmrc/bin/node --version; \
    /opt/node-lts/bin/node --version; \
    rm -rf /tmp/node-dl

COPY --from=uv-builder /tmp/uv-reqs.txt /tmp/uv-reqs.txt
COPY requirements.txt /tmp/requirements.txt

RUN set -eux; \
    pip install --no-cache-dir --no-deps --require-hashes --force-reinstall -r /tmp/uv-reqs.txt; \
    python3 -c "import importlib.metadata as im, pathlib, re; reqs = {m.group(1).lower(): m.group(2) for s in (l.strip() for l in pathlib.Path('/tmp/requirements.txt').read_text(encoding='utf-8').splitlines()) if s and not s.startswith('#') and 'win32' not in s and (m := re.fullmatch(r'([A-Za-z0-9._-]+)==([^\\s;]+).*', s))}; actual = {k: im.version(k) for k in reqs}; assert actual == reqs, (actual, reqs); print('PARITY_OK', sorted(actual.items()))"; \
    ! command -v uv >/dev/null 2>&1; \
    rm -f /tmp/uv-reqs.txt /tmp/requirements.txt

RUN getent passwd 1000 >/dev/null || useradd -u 1000 -U -m -d /home/tester -s /bin/bash tester
