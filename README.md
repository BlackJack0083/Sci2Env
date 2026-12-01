# 研境 · 后端

单项目工作台，用一道三条距离观测的均值题走通专家提案、人工立项、候选实现、独立评审、环境登记与内部快照交付。浏览器提供五种演示身份。数据与评审记录保存在服务端，刷新后可从同一任务链接继续。

## 启动

本仓库包含 FastAPI、数据存储、候选环境构建、验收、导出和测试。需要 Python 3.10–3.12、uv 和 Git。在本仓库根目录执行：

```sh
uv sync --frozen
uv run pytest -q
uv run uvicorn backend.app:app --host 127.0.0.1 --port 20801
```

独立访问 [API 文档](http://127.0.0.1:20801/docs) 和 [OpenAPI JSON](http://127.0.0.1:20801/openapi.json)。开发默认数据目录为仓库下的 `var/`，测试使用单独的临时数据库。Docker 验证另需可用的本机 Docker daemon。

## 服务器部署

本仓库的 SSH 远端为 `pjlab-datatools:/data/project/git/science-env-backend.git`，部署工作区为 `/data/project/science-env-backend`。服务器上的 API 使用 tmux 会话 `sci-env-api`。服务启动和操作线上数据的 CLI 都需要使用同一数据根目录。启动设置如下。

```sh
export SCIENCE_ENV_DATA=/data/project/science-env-data
export SCIENCE_ENV_CACHED_BASE=science-env/base:d497f3e5689c
uv run --frozen uvicorn backend.app:app --host 127.0.0.1 --port 20801
```

前端 SSH 远端为 `pjlab-datatools:/data/project/git/science-env-frontend.git`，独立部署于端口 20800。Mac 通过 SSH 端口转发访问两个入口。

```sh
ssh -NT -L 127.0.0.1:20800:127.0.0.1:20800 -L 127.0.0.1:20801:127.0.0.1:20801 pjlab-datatools
```

## 从提案到环境版本

| 阶段 | 浏览器操作 | 持久化结果 |
| --- | --- | --- |
| Node 1 · 专家 | 新建提案或选择内置样例，保存后可上传数据、方法文档、工具源码。提交版本并自检，按提示继续修订。 | 每次提交固化提案内容、材料哈希与规则检查记录。Python 工具仅静态提取函数签名。可选模型评议单独保存。 |
| Node 2 · 领域评审 | 阅读指定版本，填写科学依据，批准立项或退回修订。 | 审核决定关联提案版本，旧稿和意见保留在版本历史中。 |
| Node 3 · 工程人员、专家 | 生成本地候选，或显式调用实现模型。专家核对固定提交及报告，可退回实现。 | 本地 Git 草稿分支、候选 commit、候选包及证据。返修沿同一提交历史追加。内置题自动实测 oracle、错误解与 Nop。 |
| Node 4 · 技术评审、领域评审、维护者 | 技术评审生成结构报告，登记三种试跑演练，领域与技术角色各自签字，维护者登记演示版本。 | 审核、演练、签字均关联候选 commit。增加试跑或重新审查须重签。登记写入本地 main 与 demo 标签。演练 reward 为 null。 |

右上角可切换身份。领域和技术签字代表两种角色；账号身份验证、人员分派和独立人员校验属于后续多人部署范围。通用提案当前可以评审、生成和下载源码，只有内置参考题具备进入演示版本库的验证链。

## Agent 与执行边界

| 配置 | 用途 |
| --- | --- |
| `SCIENCE_ENV_MODEL_BASE_URL` | 管理员批准的 OpenAI-compatible HTTP 网关根路径，可含 `/v1`。 |
| `SCIENCE_ENV_REVIEW_MODEL` | Node 1 的提案评议模型。 |
| `SCIENCE_ENV_IMPLEMENT_MODEL` | Node 3 的实现模型。 |
| `SCIENCE_ENV_MODEL_API_KEY` | 网关需要鉴权时通过服务进程环境注入。 |
| `SCIENCE_ENV_CACHED_BASE` | Docker 离线缓存标签。设置时比对官方固定镜像的 linux/amd64 配置摘要；此演示服务器使用 `science-env/base:d497f3e5689c`。 |
| `SCIENCE_ENV_DATA` | SQLite、材料和任务候选仓库的根目录，默认是项目下的 `var/`。 |

专家按“获取评议意见”后才会发送已保存的文字。工程人员按“调用实现模型生成源码”会发送已批准提案、返修意见与材料元数据。附件字节保存在服务端。生成结果写入六个指定文件，供下载审查。默认部署未配置模型网关。

内置均值题有独立的 solver / verifier Dockerfile；普通本地检查使用仓库内的固定脚本和合成数据。对于处在“待专家确认”的内置题，在可以拉取基础镜像的 Docker 主机上可点击工程人员的“构建并验证容器”，或执行以下命令。

```sh
uv run python -m backend.sandbox TASK_ID
```

CLI 可用 `--cached-base science-env/base:d497f3e5689c` 显式选择已验证缓存。该命令构建两份镜像，在禁网、限额的独立容器中分别运行参考解和评分器，最后回收容器，把本机 image ID 和各组分数写回同一提交。构建失败不会生成成功报告。自定义源码不会在宿主机执行。Node 4 的结构审查是规则检查，三种演练只检查输入交接流程；真实的 Review Agent、Harbor/E2B rollout、远程回收及 frontier + hint 的可解性验收仍待联调。

## Git、材料与训练索引

以下路径以 `SCIENCE_ENV_DATA` 为根，默认值为 `var/`。

| 相对路径或仓库 | 内容与用途 |
| --- | --- |
| 后端仓库 | API、uv 依赖锁、测试和合成样例。前端与任务候选各自版本管理。 |
| `workbench.db` | 草稿、冻结版本、审核、候选引用、评测及审计事件。版本号用于拒绝过期写入。 |
| `blobs/<sha256>` | 原始科研材料按字节哈希存放。单文件演示上限 32 MiB，附件原件不进 Git。 |
| `candidates/<task_id>/<commit>/` | 候选 Git 工作树，包含 `proposal.json`、材料描述和 `workspace/<task_id>/`。内部源码下载供维护者查看完整题包。 |

已登记的任务可导出到一个不可变目录，以便 Lab 工作目录与训练读取方各取所需。下载 ZIP 仅用于人工传递源码。用以下命令生成目录。

```sh
uv run python -m backend.snapshot TASK_ID "${SCIENCE_ENV_DATA:-var}/snapshots"
```

生成 `<目标目录>/<task_id>/<commit>/`。从 `training/index.parquet` 读取一行，用 `version` 核对 Git 提交，用 `workspace_path` 定位 Harbor 任务根，用 `instruction_path`、`verifier_path` 找题面与评分入口。`jsonl/index.jsonl` 提供同版本的目录索引，`manifest.json` 给出文件 SHA-256，`evidence.json` 记录各类证据。快照是内部评审视图，包含参考解及评分器。训练端应按角色选择性挂载，当前数据的 `split=demo`、`demo_only=true`，注册表镜像摘要留空。

私有参考项目 `sjasonhhh/task-builder@564c9204` 的 `run_task.sh`、输入输出目录、E2B provider 和 rollout ID 用于对照后续适配；本版独立运行。部署采用 SQLite 与本地文件，Git 托管、PostgreSQL 迁移、对象存储、分布式作业与平台账户可以分别接入。

### 服务器上的已验收样例

任务 `7fd44ec5395441bb` 的候选提交为 `da1e4654590ec7b971b08482f6c8c197b6adb964`。浏览器打开 [双容器验证样例](http://127.0.0.1:20800/?task=7fd44ec5395441bb)，选择「实现与评测」可查看两份镜像 ID，以及正确解 1、错误解 0、空提交 0 的容器实测报告。登记后可直接下载 Parquet 行。对于带容器实测的交付，行内的 `solver_local_image_id`、`verifier_local_image_id` 可在本机 Docker 查到对应镜像，`evidence_path` 指向本次审核报告。

服务器已缓存内置题固定的 python linux/amd64 镜像。服务进程设置 `SCIENCE_ENV_CACHED_BASE=science-env/base:d497f3e5689c`。缓存内容与 Dockerfile 的官方基础镜像有相同的配置摘要与文件系统层。
