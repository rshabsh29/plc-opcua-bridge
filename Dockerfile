FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
 && useradd --system --uid 10001 bridge \
 && mkdir -p /app/certs && chown bridge /app/certs

USER bridge
ENTRYPOINT ["plc-bridge"]
CMD ["run", "-c", "/config/config.yaml"]
