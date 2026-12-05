//! 长期备份（CNEPG_BACKUP_BUNDLES）集成测试：复制成功、重复 ingest 跳过、篡改后拒绝（append-only）、远端来源也落备份、可选清理。
mod common;

use std::{collections::BTreeMap, path::{Path, PathBuf}};

use cnepg_server::config::Config;
use common::*;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

fn backup_dir(s: &TestServer, d: &str) -> PathBuf {
    s.data.path().join("data").join("bundles").join(d)
}

async fn bundles(s: &TestServer) -> BTreeMap<String, Value> {
    let (_, _, body) = get_json(&s.url("/v1/bundles")).await;
    body["items"]
        .as_array()
        .expect("items")
        .iter()
        .map(|b| (String::from(b["path"].as_str().unwrap()), b.clone()))
        .collect()
}

fn find<'a>(m: &'a BTreeMap<String, Value>, dir: &Path) -> &'a Value {
    let key = dir.display().to_string();
    m.get(&key).unwrap_or_else(|| panic!("no bundle row for {key}: {m:?}"))
}

/// 在临时目录构造同 D、不同内容且 checksums 自洽的 bundle（用于 append-only 冲突测试）。
fn divergent_copy(src: &Path, dst: &Path) {
    fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
        for e in std::fs::read_dir(dir).expect("read_dir").flatten() {
            if e.path().is_dir() {
                walk(&e.path(), out);
            } else {
                out.push(e.path());
            }
        }
    }
    let mut files = Vec::new();
    walk(src, &mut files);
    let mut sums: BTreeMap<String, Value> = BTreeMap::new();
    for f in files {
        let rel = f.strip_prefix(src).expect("rel").to_string_lossy().replace('\\', "/");
        let mut bytes = std::fs::read(&f).expect("read");
        if rel == "site/d/2026-12-05/cctv2.cn.json" {
            let text = String::from_utf8(bytes).expect("utf8").replace("经济半小时", "经济半小时（改）");
            bytes = text.into_bytes();
        }
        if rel != "checksums.json" {
            let normalized = rel == "site/index.json";
            sums.insert(
                rel.clone(),
                json!({ "bytes": bytes.len(), "sha256": if normalized { String::new() } else { hex::encode(Sha256::digest(&bytes)) }, "normalized": normalized }),
            );
        }
        let target = dst.join(&rel);
        std::fs::create_dir_all(target.parent().unwrap()).expect("mkdir");
        std::fs::write(&target, &bytes).expect("write");
    }
    // index.json 需要 normalized 校验和：直接复制原 bundle 的 checksums.json，再把被改文件的哈希替换掉
    let mut orig: Value = serde_json::from_str(&std::fs::read_to_string(src.join("checksums.json")).expect("sums")).expect("json");
    for (rel, entry) in sums {
        if rel != "site/index.json" {
            orig["files"][&rel]["sha256"] = entry["sha256"].clone();
            orig["files"][&rel]["bytes"] = entry["bytes"].clone();
        }
    }
    std::fs::write(dst.join("checksums.json"), serde_json::to_vec(&orig).expect("json")).expect("write checksums");
}

#[tokio::test]
async fn backup_copies_bundle_reverifies_and_records() {
    let s = start().await;
    let dst = backup_dir(&s, "2026-12-05");
    assert!(dst.join("manifest.json").is_file(), "完整复制到 <data>/bundles/<D>/");
    assert!(dst.join("site/d/2026-12-04/cctv1.cn.json").is_file());
    assert_eq!(
        std::fs::read(dst.join("site/d/2026-12-04/cctv1.cn.json")).unwrap(),
        std::fs::read(fixture("bundle-2026-12-05").join("site/d/2026-12-04/cctv1.cn.json")).unwrap(),
        "备份与来源逐字节一致"
    );
    let rows = bundles(&s).await;
    let good = fixture("bundle-2026-12-05");
    let b = find(&rows, &good);
    assert_eq!(b["backupStatus"], "copied");
    assert_eq!(b["backedUp"], true);
    assert!(b["backupPath"].as_str().unwrap().replace('\\', "/").ends_with("/bundles/2026-12-05"), "{b}");
    assert!(b["backupVerifiedAt"].as_str().unwrap().ends_with("+08:00"));
    assert!(b["backupDetail"].is_null());
}

#[tokio::test]
async fn repeat_ingest_skips_copy_and_reingest_finds_existing() {
    let s = start().await;
    let dst = backup_dir(&s, "2026-12-05");
    let mtime = std::fs::metadata(&dst).unwrap().modified().unwrap();
    let again = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    let good = fixture("bundle-2026-12-05");
    assert_eq!(again.skipped(), 1, "{}", again.summary());
    assert_eq!(std::fs::metadata(&dst).unwrap().modified().unwrap(), mtime, "未变化的 bundle 不会再动备份目录");

    let full = cnepg_server::ingest::ingest_all(&s.ctx, true).await;
    assert_eq!(full.ingested(), 1, "{}", full.summary());
    assert!(full.summary().contains("backup already present"), "{}", full.summary());
    let rows = bundles(&s).await;
    let b = find(&rows, &good);
    assert_eq!(b["backupStatus"], "exists");
    assert_eq!(b["backedUp"], true);
    assert!(b["backupVerifiedAt"].is_string(), "既有副本被重新复核");
}

#[tokio::test]
async fn divergent_bundle_for_same_d_is_refused_not_overwritten() {
    let other = tempfile::tempdir().expect("tempdir");
    let other_dir = other.path().join("bundle-2026-12-05-divergent");
    divergent_copy(&fixture("bundle-2026-12-05"), &other_dir);
    let s = start_with(test_config(Default::default(), vec![], vec![]), None, false).await;
    let good = fixture("bundle-2026-12-05");
    let first = cnepg_server::ingest::ingest_bundle(&s.ctx, &good, false).await;
    assert_eq!(first.outcome, cnepg_server::ingest::Outcome::Ingested, "{}", first.detail);
    let second = cnepg_server::ingest::ingest_bundle(&s.ctx, &other_dir, false).await;
    assert_eq!(second.outcome, cnepg_server::ingest::Outcome::Ingested, "数据本身有效，照常入库：{}", second.detail);
    assert!(second.detail.contains("backup refused"), "{}", second.detail);

    let rows = bundles(&s).await;
    let g = find(&rows, &good);
    assert_eq!(g["backupStatus"], "copied");
    let o = find(&rows, &other_dir);
    assert_eq!(o["backupStatus"], "conflict");
    assert_eq!(o["backedUp"], false);
    assert!(o["backupPath"].is_null());
    assert!(o["backupDetail"].as_str().unwrap().contains("append-only"));
    // 既有备份未被覆盖
    assert_eq!(
        std::fs::read(backup_dir(&s, "2026-12-05").join("site/d/2026-12-05/cctv2.cn.json")).unwrap(),
        std::fs::read(good.join("site/d/2026-12-05/cctv2.cn.json")).unwrap()
    );
    assert!(!std::fs::read_dir(s.data.path().join("data").join("bundles")).unwrap().any(|e| e.unwrap().file_name().to_string_lossy().starts_with('.')), "没有残留的临时目录");
}

#[tokio::test]
async fn remote_tar_gz_source_is_backed_up_too() {
    let bytes = tar_gz_dir(&fixture("bundle-2026-12-05"), "bundle-2026-12-05");
    let url = serve_bytes("/bundle-2026-12-05.tar.gz", "application/gzip", bytes).await;
    let s = start_with(test_config(Default::default(), vec![], vec![url]), None, false).await;
    let report = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(report.ingested(), 1, "{}", report.summary());
    assert!(report.summary().contains("backup copied"), "{}", report.summary());
    assert!(backup_dir(&s, "2026-12-05").join("checksums.json").is_file(), "解压后的远端 bundle 同样落到备份目录");
    let (_, _, b) = get_json(&s.url("/v1/bundles")).await;
    assert_eq!(b["items"][0]["backupStatus"], "copied");
}

#[tokio::test]
async fn backup_can_be_disabled_and_keep_days_prunes_old_backups() {
    // 关闭备份
    let s = start_with(Config { backup_bundles: false, ..test_config(Default::default(), vec![fixture("bundle-2026-12-05")], vec![]) }, None, false).await;
    cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert!(!backup_dir(&s, "2026-12-05").exists());
    let (_, _, b) = get_json(&s.url("/v1/bundles")).await;
    assert_eq!(b["items"][0]["backupStatus"], "disabled");
    assert_eq!(b["items"][0]["backedUp"], false);

    // keep_days = 0（默认）永久保留；keep_days = 1 时，距今天超过 1 天的 D 被清理
    let s2 = start().await;
    assert!(backup_dir(&s2, "2026-12-05").exists());
    let mut cfg = test_config(s2.data.path().join("data"), vec![], vec![]);
    cfg.backup_keep_days = 1;
    let later = cnepg_server::build_context(cfg, fixed_clock("2026-12-10T09:00:00+08:00")).await.expect("ctx");
    cnepg_server::ingest::ingest_all(&later, false).await;
    assert!(!backup_dir(&s2, "2026-12-05").exists(), "旧备份被清理");
}

#[tokio::test]
async fn tampered_existing_backup_is_reported_as_conflict() {
    let s = start().await;
    let target = backup_dir(&s, "2026-12-05").join("corrections.json");
    std::fs::write(&target, b"[1]").expect("tamper backup");
    let full = cnepg_server::ingest::ingest_all(&s.ctx, true).await;
    assert!(full.summary().contains("backup refused"), "{}", full.summary());
    let rows = bundles(&s).await;
    let b = find(&rows, &fixture("bundle-2026-12-05"));
    assert_eq!(b["backupStatus"], "conflict");
    assert_eq!(b["backedUp"], false);
    assert!(b["backupDetail"].as_str().unwrap().contains("复核失败"), "{b}");
    assert_eq!(std::fs::read(target).unwrap(), b"[1]", "被篡改的备份也不会被覆盖（需人工处理）");
}
