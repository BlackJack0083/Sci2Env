# H Sysbox supplies the isolation. This image supplies the outer Harbor controller.
FROM docker:26.1.3-dind@sha256:76ba10a4aed708c7b2db09d45740d711edf707f7368f6808bd32a53eaed33404 AS engine
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git iproute2 iptables procps \
    && rm -rf /var/lib/apt/lists/*
COPY --from=engine /usr/local/bin/docker /usr/local/bin/dockerd /usr/local/bin/docker-init /usr/local/bin/docker-proxy /usr/local/bin/containerd /usr/local/bin/containerd-shim-runc-v2 /usr/local/bin/ctr /usr/local/bin/runc /usr/local/bin/
RUN curl -fsSL --retry 3 -o /tmp/docker-compose https://github.com/docker/compose/releases/download/v2.39.4/docker-compose-linux-x86_64 \
    && echo '7af95166a730b87e172d4fc9aefea8725d3c6c7327d59149267b452114ddb7d4  /tmp/docker-compose' | sha256sum -c - \
    && install -Dm755 /tmp/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose \
    && rm /tmp/docker-compose

WORKDIR /opt/scienv
COPY pyproject.toml uv.lock ./
RUN python -m pip install --no-cache-dir uv==0.13.12 \
    && uv sync --locked --no-dev --no-install-project --no-cache --python /usr/local/bin/python3.12
ENV PATH="/opt/scienv/.venv/bin:${PATH}"
RUN docker --version && dockerd --version && docker compose version && harbor --version
CMD ["sleep", "infinity"]
