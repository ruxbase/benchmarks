# syntax=docker/dockerfile:1
# Ruxbase server with the Go extensions of the ext_go_* scenarios.
#
#   docker build --build-context engine=<ruxbase checkout> -t <tag> extensions/goapp
#
# Dependency versions and checksums come from the engine's own go.mod and go.sum.
# The PostgreSQL client tools of the stock image (backups only) are not included.
ARG GO_BUILDER_IMAGE=golang:1.27.4-trixie@sha256:430985542100b871e108ccc00e8dcc5eef08ca14ee5825e98ebf563d8ffec4ee
ARG RUNTIME_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

FROM ${GO_BUILDER_IMAGE} AS build
COPY --from=engine go.mod go.sum /engine/
RUN cd /engine && go mod download
COPY --from=engine . /engine
WORKDIR /src
COPY go.mod main.go extensions.go ./
RUN cp /engine/go.sum go.sum \
    && CGO_ENABLED=0 go build -mod=mod -trimpath -buildvcs=false -ldflags "-s -w" -o /out/ruxbase .

FROM ${RUNTIME_IMAGE}
RUN groupadd --system --gid 10001 ruxbase \
    && useradd --system --uid 10001 --gid ruxbase --home-dir /app --shell /usr/sbin/nologin ruxbase \
    && mkdir -p /app/ruxbase_data \
    && chown -R ruxbase:ruxbase /app
COPY --from=build /out/ruxbase /usr/local/bin/ruxbase
WORKDIR /app
USER 10001:10001
EXPOSE 8090
ENTRYPOINT ["ruxbase"]
CMD ["serve", "--http=0.0.0.0:8090", "--dir=/app/ruxbase_data"]
