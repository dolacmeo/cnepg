# cnepg-server 多阶段构建：cargo-chef 缓存依赖层 → builder 编译 → debian-slim 运行时。
# rusqlite[bundled] 需要 C 编译器：rust:*-slim 镜像自带 gcc，不需要额外安装。
# 构建：docker build -t cnepg-server:local .
# 运行：docker run --rm -p 127.0.0.1:8080:8080 -v cnepg-data:/data -v "$(pwd)/../dist/bundle:/bundles:ro" \
#         -e CNEPG_BUNDLE_DIRS=/bundles cnepg-server:local
ARG RUST_IMAGE=rust:1-slim-bookworm
# 可选：crates.io 镜像源，只在网络到 crates.io 很慢时用（如 --build-arg CARGO_MIRROR=sparse+https://rsproxy.cn/index/）；
# 留空（默认，GitHub Actions）即直连 crates.io。chef 阶段写入 ~/.cargo/config.toml，planner / builder 继承。
ARG CARGO_MIRROR=

FROM ${RUST_IMAGE} AS chef
ARG CARGO_MIRROR
RUN if [ -n "${CARGO_MIRROR}" ]; then \
      printf '[source.crates-io]\nreplace-with = "mirror"\n\n[source.mirror]\nregistry = "%s"\n' "${CARGO_MIRROR}" > "${CARGO_HOME}/config.toml"; \
    fi \
 && cargo install cargo-chef --locked
WORKDIR /app

FROM chef AS planner
COPY . .
RUN cargo chef prepare --recipe-path recipe.json

FROM chef AS builder
COPY --from=planner /app/recipe.json recipe.json
RUN cargo chef cook --release --recipe-path recipe.json
COPY . .
RUN cargo build --release --bin cnepg-server

FROM debian:bookworm-slim AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home /data cnepg \
 && mkdir -p /data && chown cnepg:cnepg /data
COPY --from=builder /app/target/release/cnepg-server /usr/local/bin/cnepg-server
ENV CNEPG_LISTEN=0.0.0.0:8080 \
    CNEPG_DATA_DIR=/data \
    RUST_LOG=info
VOLUME ["/data"]
EXPOSE 8080
USER cnepg
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["cnepg-server", "--healthcheck"]
ENTRYPOINT ["cnepg-server"]
