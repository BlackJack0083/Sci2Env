ARG PYTHON_BASE=python:3.12-slim@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217
FROM ${PYTHON_BASE}
WORKDIR /tests
COPY test.sh /tests/test.sh
RUN chmod 0755 /tests/test.sh
