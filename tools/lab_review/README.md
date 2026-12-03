# H 沙盒实现评审联调

该入口供内网维护者手动验证已选定的 PR 提交。当前 GitHub 的 `/review` 仍由原 workflow 处理。自动接入时由原入口完成权限和提案状态检查，再调用本 CLI。

提交机需要读目标 Git 仓库、访问 H 控制面和 S3。先获取 PR 的提交对象。命令会向 origin 核对 PR head，仅打包指定目录里已提交的普通文件。rubric 和 worker 来自受信任的工具 checkout。一个 S3 前缀对应一个仓库。

| 配置 | 用途 |
|---|---|
| `SANDBOX_BASE_URL`, `SANDBOX_PROJECT`, `SANDBOX_AK`, `SANDBOX_SK` | H API 的 v1 基址、项目与凭据 |
| `SCI2ENV_SANDBOX_IMAGE` | 可以启动 Docker 的 Sysbox 镜像。预装 Compose 和 Harbor 0.27.0 |
| `SCI2ENV_S3_ENDPOINT`, `SCI2ENV_TRIAL_STORE` | 内网 S3 地址和 `s3://bucket/prefix` |
| AWS 标准凭据 | 供提交与收集端访问指定 S3 前缀。worker 接收单个对象的短期签名地址 |
| `SCI2ENV_REVIEW_MODEL`, `SCI2ENV_MODEL_URL`, `SCI2ENV_MODEL_KEY` | Terminus-2 使用的 OpenAI 兼容模型名（例如 `openai/ecnu-max`）、API 基址和密钥 |
| `SCI2ENV_LOCK_DIR` | 同一提交机默认用本机状态目录加文件锁。多个提交机共享前缀时须使用同一个支持 `flock` 的挂载目录，或把提交集中到同一节点 |
| `GH_TOKEN` | 仅自动更新 PR 评论时使用，需要该项目 PR 评论的写权限 |

```bash
git fetch origin "refs/pull/$PR/head"
uv run tools/sandbox_jobs.py submit --pr "$PR" --sha "$SHA" --request "$REQUEST" --task "$TASK"
uv run tools/sandbox_jobs.py collect --pr "$PR" --request "$REQUEST"
```

`REQUEST` 是同一 PR 内递增的请求编号。重复提交同一编号会返回已有请求，有意重跑时使用新的编号。联调基础镜像时，给 submit 加 `--bootstrap` 可临时安装经校验的 Compose 和固定版本的 Harbor。提交只等到沙盒确认接单；任务完成后，worker 先上传报告，再写完成记录。沙盒租期 30 分钟。收集命令返回状态、SHA、运行编号及评审反馈，并回收已结束的实例。省略 `--request` 可查看同一 PR 的全部请求。

如需回写同一条评论，先创建以 `<!-- sci2env-lab-review -->` 开头、包含反引号包裹的完整 SHA 的联调占位评论。在 collect 命令后追加 `--publish OWNER/REPO --comment-id ID`。发布前核对当前 head、最近请求和评论归属。报告中的 rubric 未通过项作为评审意见展示，模型调用失败则显示执行失败。

## 固化 H 执行镜像

`tools/lab_review/image/` 是外层 Sysbox 执行镜像的构建目录。镜像提供 Python 3.12、Docker Engine/CLI 26.1.3、Compose v2.39.4 和 Harbor 0.27.0。Python 依赖由该目录的 `uv.lock` 锁定。每次评审仍由可信 checkout 提供 worker 和 rubric，任务里的 `environment/Dockerfile` 和 `tests/Dockerfile` 继续分别定义 solver 和 verifier 环境。

在能拉取构建依赖的 Linux/amd64 Docker 主机上，先将 `SCI2ENV_IMAGE_REGISTRY` 设为 H 沙盒镜像页面显示的仓库域名，再从仓库根目录执行以下命令。若构建机和推送机分开，可用 `docker save` 和 `docker load` 传递同一份构建产物。

```bash
repo="${SCI2ENV_IMAGE_REGISTRY}/${SANDBOX_PROJECT}/scienv-harbor-worker"
version=$(git rev-parse --short=12 HEAD:tools/lab_review/image)
docker build --platform linux/amd64 -t "$repo:$version" tools/lab_review/image
docker run --rm "$repo:$version" sh -ec 'python --version; dockerd --version; docker compose version; harbor --version'
docker login "$SCI2ENV_IMAGE_REGISTRY"
docker push "$repo:$version"
docker image inspect "$repo:$version" --format '{{range .RepoDigests}}{{println .}}{{end}}'
```

使用沙盒镜像页面提供的项目仓库账号。将推送后得到的完整 `仓库名@sha256:摘要` 赋给 `SCI2ENV_SANDBOX_IMAGE`；CLI 会按 Sysbox 运行时新建实例。执行常规 submit 即可使用预装工具。若使用 H 的环境模板，可将相同镜像 URI 和 `extensions.runtime=sysbox` 填入模板。当前 CLI 通过镜像 URI 冷启动，项目也可以单独管理预热池。
