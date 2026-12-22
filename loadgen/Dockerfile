# syntax=docker/dockerfile:1
# The workload generator. The container stays idle; the runner executes
# /loadgen <subcommand> in it, so that every trial has the same limits.
#
# The defaults are "images" of configs/single-host.json.
ARG GO_BUILDER_IMAGE=golang:1.27.4-trixie@sha256:430985542100b871e108ccc00e8dcc5eef08ca14ee5825e98ebf563d8ffec4ee
ARG RUNTIME_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

FROM ${GO_BUILDER_IMAGE} AS build
WORKDIR /src
COPY go.mod *.go ./
RUN CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w" -o /loadgen .

FROM ${RUNTIME_IMAGE}
COPY --from=build /loadgen /loadgen
CMD ["sleep", "infinity"]
