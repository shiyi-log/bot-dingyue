# bot-dingyue 独立发布

[组织仓库](https://github.com/shiyi-work/bot-dingyue)发布 GitHub 正式版，随后同步到[个人仓库](https://github.com/shiyi-log/bot-dingyue)。工作流文件沿用 `fuwu-release.yml`，正式发布仍在 GitHub 上创建标签、Release 和附件。本流程不写入 Fuwu，不切换线上服务。原项目 `shiyi-work/bot` 的发布记录、下载渠道和凭据不参与本项目发布。

普通 CI 不申请 OIDC 令牌。只有本仓库从 `main` 手动发版并指定版本时，发行构建和发布任务才通过 GitHub OIDC 获取临时 AWS 凭据，在私有 S3 桶中交接已验证的构建产物，保留 7 天。配置仓库变量 `S3_ARTIFACT_BUCKET`、`S3_ARTIFACT_REGION` 和 `S3_ARTIFACT_ROLE_ARN`。正式附件仍由 GitHub Release 发布。

## 准备候选

1. 以组织 `main` 为基线开发。核对 `pyproject.toml` 和 `uv.lock` 的版本，更新 `CHANGELOG.md` 与 `docs/version-record.md`，运行本地测试。
2. 两个仓库相互独立。向个人仓库推送功能分支后，将同一候选提交推送到组织仓库的同名功能分支，核对两个分支的完整 SHA 相同。从组织功能分支向组织 `main` 提交 PR。
3. 完成独立 Codex 审查、PR Agent 审查和组织 PR 的 CI 检查，解决阻断意见，再按分支保护规则合并。候选或基线有变更时重新核验。
4. 组织 `main` 每次更新后立即启动个人 `main` 同步，按个人仓库的保护规则完成检查后快进，保留组织的原始提交。出现分叉时停止同步。核对实际合并提交，快进本地 `main`，清理已完整合入且没有其他用途的功能分支。发版前确认组织 `main` 对应提交的 CI 已通过。

## 分支同步与制品交接前置条件

- 继续已有 PR 时先核对组织功能分支、个人同名分支和 PR 头提交。检查待发送的全部提交和文件。个人分支缺失时，获准推送后从已核实的候选提交创建。已有分支只允许快进。发现分叉或远端新增提交时先停下复核。
- 确认三个仓库变量均可用于发行作业。按[仓库的 OIDC 主体格式](https://docs.github.com/en/actions/reference/security/oidc)核对角色信任，匹配组织仓库和 `main` 分支。启用不可变主体时，`sub` 包含组织和仓库的固定 ID。
- 核对私有桶区域、仓库专属前缀的列举、带标签写入、读取和中止分段上传权限。核实已完成对象的[生命周期规则](https://docs.aws.amazon.com/AmazonS3/latest/userguide/intro-lifecycle-filters.html)按 `retention=7` 设置七天过期。工作流仅写标签，不配置桶规则。
- 单独核对[未完成分段上传的清理规则](https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpu-abort-incomplete-mpu-lifecycle-config.html)。检查 `AbortIncompleteMultipartUpload` 已启用，范围覆盖本仓库的对象前缀，不使用标签筛选。记录从上传开始计算的清理天数，核对隔离环境中断上传后的清理证据，避免残留分段持续计费。缺少配置或证据时记录为待核验。
- 真实交接需要记录工作流运行编号、尝试号和提交 SHA。上传作业将原始对象键及上传前计算的 ZIP SHA-256 通过 GitHub Actions 输出传给发布作业。核对发布作业使用的键、摘要和提交。仅重试发布时也只能读取原构建指定的对象。输出缺失或校验不符时停止，不按名称改取其他对象。

## 发布和核验

[组织发行工作流](https://github.com/shiyi-work/bot-dingyue/actions/workflows/fuwu-release.yml)校验成功后会直接公开发布。仅在获准正式发行时选择 `main`，输入与 `pyproject.toml` 相符、尚未使用的三段单数字版本。不要用已发布版本试跑。

核对工作流的提交 SHA 与获准发布的合并提交一致。工作流执行 Django、MySQL 和 Vben 检查，打包已测试的代码和同一提交的前端产物。发布任务核验标签、文件大小及 SHA-256，将草稿转为正式版并标记为 Latest。下载以下三个附件核对结果。

| 附件 | 核验内容 |
| --- | --- |
| `manifest.json` | 项目 `bot-dingyue`，仓库 `shiyi-work/bot-dingyue`，发行 ID `bot-dingyue-vX.Y.Z`，标签 `vX.Y.Z`，完整 Git 提交及 `assets.python` |
| `SHA256SUMS` | 对归档运行 `shasum -a 256 -c SHA256SUMS`，并比对清单记录的校验文件摘要 |
| `bot-dingyue-python-X.Y.Z.tar.gz` | 归档根目录 `bot-dingyue-X.Y.Z/`，含 Django 运行代码、迁移、`uv.lock` 和 `frontend-dist/` 中的 Vben 构建 |

组织发行核验通过后，复核三方 `main` 的同步结果，再同步原标签对象和正式版的标题、说明、Latest 状态及三个原始附件。个人镜像保留清单中的组织仓库身份。确认三方标签均指向锁定的发行提交，并核对两份 Release 的每个附件大小和 SHA-256。`main` 可以领先发行标签。

## 重试和回退

发行上传要求每个输入都包含可用文件。下载使用新的目标目录，所有归档通过提交、摘要和解压检查后才整体移入。失败后保留原有目录，重试时使用干净的工作目录。

首次发布中断时优先重跑失败的发布任务，复用同一次通过验证的构建。已存在的同版草稿只上传缺失附件。标签指向不同提交、同名附件摘要不一致或已发布版本有冲突时保留现场。已发布内容需修复时通过新版本交付。应用和数据库的回退限制见[版本记录](version-record.md)。

## 本地验证

`Django offline checks` 在生成临时密钥前用内存存储和临时目录运行传输测试。无需 AWS 凭据。普通 PR 跳过发行构建，离线测试无法验证真实 OIDC 换证及 S3 读写。

```bash
uv run --no-sync python -m unittest discover -s .github/actions/s3-artifact -p 'test_transfer.py' -v -b
uv run --no-sync python -m unittest discover -s scripts -p 'test_*fuwu_release.py'
actionlint .github/workflows/ci.yml .github/workflows/fuwu-release.yml
```
