# 免费资源台账（G2-13）

> 状态：活文档 · 2026-12-04 建。D-04（Release 先行）定案后此处是额度与申请状态的唯一查询点。
> 额度来源：goals-plan §3.4（2026-12-04 查阅）。**签约或放量前请到官方定价页复核**，免费额度会变。
> 申请状态列以本机实测为准：gh CLI 未安装、无 GitHub token、R2 凭据未入 agentmem。

| 用途 | 资源 | 免费额度 | 本项目用量估算 | 申请状态 | 备注 |
|---|---|---|---|---|---|
| 归档 + 分发（**当前方案**） | GitHub Release asset | 单文件 2 GB，带宽不计费，公开仓库 | 每日 bundle ≈ 3–6 MB（gzip 后），7 天滚动 ≈ 40 MB | **阻塞：需 GitHub token**（B-01 之一） | 走 REST API `POST /repos/{owner}/{repo}/releases`；tag 形如 `bundle-2026-12-04` |
| 归档 + 分发（后接） | Cloudflare R2 | 10 GB 存储、出网 0 费、Class A 100 万次/月、Class B 1000 万次/月 | 30 天 bundle ≈ 200 MB | **阻塞：4 个凭据未入库**（B-01） | `scripts/publish_r2.py` 已就绪，缺变量自动干跑 |
| 静态站托管（D-06，**已改定**） | GitHub Pages | 站点 ≤ 1 GB、文件数无硬限、软带宽 100 GB/月、自定义域支持 | 公开面 ≈ 300 文件 / <1 MB（97 频道）；全量约 7.8k 文件 / 15 MB | **需在仓库 Settings → Pages 选 Source = GitHub Actions**（一次性） | 数据经 `site-data` 分支，Actions 构建发布；`public/_headers`（CF 缓存头）在 GH Pages 无效，可忽略 |
| 每日构建兜底（D-01） | GitHub Actions | 公开仓库免费，2,000 分钟/月（Linux） | 每次构建 ≈ 3 分钟 → 每月 ≈ 200 分钟 | **未配置**；G2-14 需先实测海外 runner 连国内源 | 失败则「只做校验不做采集」 |
| 调度（主） | Windows 计划任务 | 本机，无限 | 每日 2 次（03:30 / 11:30） | **未注册**（G2-11） | 单机不可靠 → 双时段 + 告警 + 上一版兜底 |
| CDN 加速 | jsDelivr | 免费，可引用 GitHub Release / npm | 可选 | 未使用 | 对 Release 文件加速：`cdn.jsdelivr.net/gh/<owner>/<repo>@<tag>` |
| 长期备份（可选） | HuggingFace Dataset | 免费存储 | 解析后体积约为原始的 1/6 | 未使用 | 公开数据集；商业源节目不得上传 |
| 台标 | 随 cnrtinfos 产物提供（D-05 改定） | — | 锚点 `x256/` 完成前为空，站点首字占位 | 未开始（锚点侧） | 不在 cnepg 转换 |

## 配额风险与对策

| 风险 | 触发 | 对策 |
|---|---|---|
| Pages 单文件 25 MiB | `guide.xml` 已 18.95 MiB | 只发 `guide-d*.xml.gz`；全量 XMLTV 走 Release |
| Pages 2 万文件 | 分片 7.8k + 台标 1.6k + 频道页 1.3k ≈ 10.7k（53%） | 超限时按省拆子站或把 d/ 分片按日打包 |
| Actions 海外 runner 连不上国内源 | 概率高 | G2-14 预实验；失败则 Actions 只做校验 |
| Release 被当作 CDN 滥用 | 流量异常 | 用 jsDelivr 前置；Release 只作归档源 |
| R2 凭据泄露 | — | 凭据只进 agentmem，环境变量注入，不进文件 |

## 申请清单（按顺序）

1. GitHub fine-grained token（权限：Contents 读写，用于 Release）→ `agentmem secret add github-token-cnepg --stdin`
2. Cloudflare R2 API Token + Account ID + Bucket（B-01）→ `agentmem secret add r2-cnepg --stdin`（一次录入 4 项，用 note 记字段名）
3. Cloudflare Pages 项目（连 GitHub 仓库，构建目录按 G1-13 定）
4. 安装 gh CLI（可选，REST API 可替代）
