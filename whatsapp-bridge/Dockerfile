# WhatsApp bridge (Go + whatsmeow). CGO is required by go-sqlite3.
FROM golang:1.26-bookworm AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=1 go build -trimpath -ldflags="-s -w" -o /out/whatsapp-bridge .

FROM debian:bookworm-slim
# CA roots (TLS to WhatsApp) and zoneinfo come from the build stage: no apt in the runtime image
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /usr/share/zoneinfo /usr/share/zoneinfo
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin chief \
 && mkdir -p /data/store /run/wa \
 && chown -R 10001:10001 /data /run/wa \
 && chmod 700 /data /run/wa
COPY --from=build /out/whatsapp-bridge /app/whatsapp-bridge
USER 10001:10001
ENV STORE_DIR=/data/store \
    SESSION_RUNTIME_DIR=/run/wa \
    BRIDGE_LISTEN_ADDR=127.0.0.1:8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["/app/whatsapp-bridge", "healthcheck"]
ENTRYPOINT ["/app/whatsapp-bridge"]
