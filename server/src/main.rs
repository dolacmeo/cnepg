//! cnepg-server 二进制：环境变量配置 → 启动时 ingest → HTTP 服务（+ 可选周期刷新）。
//!
//! 用法：cnepg-server [--reingest] [--ingest-only] [--dump-openapi [PATH]]
use std::{path::PathBuf, time::Duration};

use anyhow::{Context, Result, bail};
use cnepg_server::{Clock, build_context, build_router, config::Config, ingest, openapi_doc};
use tracing_subscriber::EnvFilter;

fn print_help() {
    println!(
        "cnepg-server {} — cnepg 路线一：可部署服务端
用法：cnepg-server [--reingest] [--ingest-only] [--dump-openapi [PATH]]
  --reingest            清空入库数据后全量重新 ingest
  --ingest-only         只执行 ingest（校验 checksums 并入库），不启动 HTTP 服务
  --dump-openapi [PATH] 导出 OpenAPI 到 PATH.json 与 PATH.yaml（默认 ./openapi.json）后退出
  --healthcheck         请求本机 /v1/health（供 Docker HEALTHCHECK），200 时退出码 0
环境变量：CNEPG_LISTEN、CNEPG_DATA_DIR、CNEPG_BUNDLE_DIRS、CNEPG_BUNDLE_URLS、CNEPG_REFRESH_SECS、
          CNEPG_CACHE_TTL_SECS、CNEPG_NOW_NEXT_TTL_SECS、CNEPG_PROGRAMMES_TTL_SECS、CNEPG_CACHE_CAPACITY、RUST_LOG",
        env!("CARGO_PKG_VERSION")
    );
}

fn init_tracing() {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    tracing_subscriber::fmt().with_env_filter(filter).with_target(false).init();
}

#[tokio::main]
async fn main() -> Result<()> {
    init_tracing();
    let mut reingest = false;
    let mut ingest_only = false;
    let mut dump: Option<PathBuf> = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--reingest" => reingest = true,
            "--ingest-only" => ingest_only = true,
            "--dump-openapi" => {
                dump = Some(
                    args.next()
                        .filter(|s| !s.starts_with("--"))
                        .map(PathBuf::from)
                        .unwrap_or_else(|| PathBuf::from("openapi.json")),
                );
            }
            "--healthcheck" => return healthcheck().await,
            "--help" | "-h" => {
                print_help();
                return Ok(());
            }
            other => bail!("未知参数 {other}；用 --help 查看用法"),
        }
    }
    let cfg = Config::from_env()?;
    tracing::info!("{}", cfg.summary());

    if let Some(path) = dump {
        let doc = openapi_doc();
        let json = doc.to_json().context("OpenAPI 序列化失败")?;
        let yaml = doc.to_yaml().context("OpenAPI 序列化失败")?;
        let base = path.with_extension("");
        std::fs::write(base.with_extension("json"), json)?;
        std::fs::write(base.with_extension("yaml"), yaml)?;
        println!("OpenAPI written to {}.json and {}.yaml", base.display(), base.display());
        return Ok(());
    }

    let ctx = build_context(cfg, Clock::default()).await?;
    let report = ingest::ingest_all(&ctx, reingest).await;
    tracing::info!("{}", report.summary());
    if ingest_only {
        return Ok(());
    }

    if ctx.cfg.refresh_secs > 0 {
        let ctx = ctx.clone();
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(Duration::from_secs(ctx.cfg.refresh_secs.max(1)));
            ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
            ticker.tick().await; // 首个 tick 立即返回，启动时已 ingest 过，跳过
            loop {
                ticker.tick().await;
                let report = ingest::ingest_all(&ctx, false).await;
                tracing::info!("{}", report.summary());
            }
        });
    }

    let addr = ctx.cfg.listen;
    let listener = tokio::net::TcpListener::bind(addr).await.with_context(|| format!("监听 {addr} 失败"))?;
    tracing::info!(%addr, "cnepg-server listening");
    axum::serve(listener, build_router(ctx))
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    Ok(())
}

/// Docker HEALTHCHECK：按 CNEPG_LISTEN 的端口请求本机 /v1/health。
async fn healthcheck() -> Result<()> {
    let cfg = Config::from_env()?;
    let url = format!("http://127.0.0.1:{}/v1/health", cfg.listen.port());
    let client = reqwest::Client::builder().timeout(Duration::from_secs(4)).build()?;
    let resp = client.get(&url).send().await.with_context(|| format!("无法连接 {url}"))?;
    if !resp.status().is_success() {
        bail!("/v1/health returned {}", resp.status());
    }
    println!("healthy: {url}");
    Ok(())
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut sig) => {
                sig.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
    tracing::info!("shutdown signal received");
}
