FROM node:22.14-alpine AS builder

WORKDIR /src/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build


FROM caddy:2.9.1-alpine AS runtime

RUN addgroup -S -g 10001 appuser && \
    adduser -S -u 10001 -G appuser appuser && \
    mkdir -p /srv /data /config && \
    chown -R appuser:appuser /srv /data /config

COPY --from=builder --chown=appuser:appuser /src/frontend/dist /srv
COPY --chown=appuser:appuser docker/frontend/Caddyfile /etc/caddy/Caddyfile

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget --no-verbose --tries=1 --spider http://127.0.0.1:8080/healthz || exit 1

CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
