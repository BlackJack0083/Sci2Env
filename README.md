# Sci2Env

本分支 `feature/gitlab-h-sandbox-review` 用于内网 GitLab 迁移。GitHub Actions 维护在 `main`。两端共用任务包格式、实现 CLI、rubric 和验收规则。GitLab 的接入进度、目录约定和运行配置见[迁移说明](tools/lab_review/GITLAB.md)。

## GitHub 主线

Sci2Env 通过 GitHub Actions 管理科研任务提案、人工评审和任务包检查。上游以专家账号创建 PR，题面放在 `tasks/<domain>/<field>/<task>/instruction.md`。

## 提案如何评审

1. 面向默认分支的新任务 PR 创建后自动进入提案评审。普通 PR 和草稿 PR 都支持，后续推送、重开或切换 Ready 状态时按已有记录判断是否需要重审。它按事件锁定的提交读取非空的 `instruction.md`，并附上同一任务目录下的其余 Markdown（包括环境要求、参考方法、评分说明）。Markdown 嵌图（含引用式写法）和 HTML `<img src="…">` 中的图片会附在科学评审请求中。普通超链接作为文本保留。
2. 模型按 [TBS 提案 rubric](rubrics/task-proposal.md) 给出五档科学意见。若提案含有 `## Author Information`，科学评审会移除该章节，并使用 [作者匹配 rubric](rubrics/author-fit.md) 单独给出参考意见。
3. 工作流在 PR 发布模型意见。`Strong Accept`、`Accept`、`Uncertain` 三档通过 GitHub Reviewers 请求一名独立领域评审人裁决。`Reject`、`Strong Reject` 两档在评论中 @ 提交专家返修，PR 保持打开。领域评审人可在 **Files changed → Review changes → Request changes** 写明意见并提交，直接要求本轮提案返修。使用评论裁决时，在 **Conversation** 新发一条评论，首行复制送审通知中带版本（含轮次号时一并复制）的 `/proposal-approve`、`/proposal-revise` 或 `/proposal-decline` 命令，下一行写明理由。
4. 专家在同一 PR 修改提案 Markdown 后进入新一轮。旧版本的审批命令无法批准改过的正文。正文引用的仓库图片也属于提案材料，新增、替换、删除或改名都会触发重审。已记录图片清单的轮次可复用未受无关附件变更影响的评审。材料未变即跳过科学评审作业，混合提交中改了提案 Markdown 或引用图片则重审。模型部署或审核标准变更后可手动触发重评。维护者可以从 **Proposal review → Run workflow** 重试失败的审核。

PR 侧栏的 Labels 显示当前提案版本的人工裁决。评审人批准后显示 `proposal-approved ✅`，原生 **Request changes** 和 `/proposal-revise` 都会保持 PR 打开并提醒作者修改；人工 `/proposal-decline` 加上 `proposal-declined ❌` 并在撤下请求后关闭 PR。工作流首次使用时创建相应的仓库标签。返修或修改已评审的 Markdown 后清除旧标签，只改构建文件可沿用原裁决。PR 评论保留每轮的提交版本、理由和评审记录。三个裁决命令都会撤下本轮提案请求；返修重新送审时再发起请求。旧送审通知列出的短命令在原轮次仍有效。任务包送审后，评审人从 **Files changed → Review changes** 选择 **Approve** 或 **Request changes**。提案阶段的原生返修会关联评审原文。只提交 **Comment** 或原生 **Approve** 时，提案仍待裁决。

### 维护者配置

- [评审人名单](.github/reviewer-pool.yml) 按征集表的 8 个一级大类分组，列出 50 个二级学科。中文注释对应原名，英文键用于任务路径和 Node 2 分派。维护者在 `reviewers_by_field` 中按任务的 field 填写 GitHub 用户名，例如 `astronomy: [alice, bob]`。排除作者后如无合适人选，依次尝试 `reviewers_domain_backup` 和 `reviewers_technical`。原来的 Actions Variables `SCI2ENV_REVIEWERS_BY_FIELD`、`SCI2ENV_REVIEWERS` 有值时，优先使用原名单。
- [模型配置](.github/llm-config.yml) 供 Node 1 科学审核和本地校准共用。提案审核默认使用 `gateways.ecnu` 和 `ecnu-max`，凭据由 GitHub Actions Secret `SCI2ENV_MODEL_KEY` 提供。选择其他兼容网关时，填 `proposal_review.llm_provider` 并配置该网关条目指定的 Actions Secret。Node 1 支持 Anthropic Messages 和 OpenAI 兼容 Chat Completions。直连 Claude 时设置 `proposal_review.llm_provider: direct`、`proposal_review.model` 为账号已开通的 `claude-…` 型号，并配置 Actions Secret `ANTHROPIC_API_KEY`。切换前清除仍指向 ECNU 的 `SCI2ENV_MODEL_URL` 和 `SCI2ENV_MODEL` 覆盖值。旧版完整端点覆盖 `SCI2ENV_MODEL_URL` 配合 `SCI2ENV_MODEL_KEY` 优先使用；`SCI2ENV_MODEL` 和 `SCI2ENV_MODEL_REVISION` 仍可覆盖模型名和部署版本。线上工作流从默认分支读取这两份 YAML。
- [判分负例试验提示词](.github/hack-trial-prompt.md) 供 Node 4 验证已知错误的科学输出是否得到预期扣分。目前可由评审人手动使用，自动 rollout 待接入。

### 材料放在哪里

以河流裁弯事件目录任务为例，根据表单材料自动创建的初始 PR 可以包含以下材料。文件名为示例，参考方法和评分标准可提交文档或已有脚本。

```text
tasks/earth-sciences/geography/river-cutoff-catalogue/
├── instruction.md                  # 专家提案正文（必需）
├── environment/env_requirements.md # 软件、版本、运行条件
├── data/                           # 解题时可见的输入数据和参数
│   └── download.md                 # 大文件可提供下载地址及对应文件名
├── tools/                          # 可选，脚本、CLI 示例、Skill 或 MCP 说明
├── solution/
│   ├── solution.md                 # 专家参考步骤，或已有 solve.py / solve.sh
│   └── expected/                   # 参考输出及其对应的输入
├── tests/
│   ├── verification.md             # 指标、比较规则、容差、通过条件，或已有评分脚本
│   └── reference/                  # 仅供评分的标注或实测值（如有）
└── authoring/                      # 可选，provenance/、evidence/
```

例如，在 `tests/verification.md` 写 `![判别示例](../figures/curve.png)` 时，工作流以该 Markdown 所在目录解析路径，通过本轮 PR 提交的 Git tree 与 blob 读取图片。图片可以在先前的提交中已经存在。GitHub 粘贴的附件和可公开访问的 HTTPS 图片直链在评审时获取，URL 不变而远端内容变化不会产生 Git 提交事件。支持 PNG、JPEG、GIF 和 WebP，单图最多 5 MiB，每轮读取前 20 个不同引用；读取失败或格式不支持会在 Actions 日志中提示，继续评审可读取的材料。图片通过 Anthropic Messages 的 base64 image block 或 Chat Completions 的 `image_url` 发送。作者信息章节中的配图不参与科学评审。

可以同时提交数据、工具和脚本，供后续构建和验收使用。提案评审核对 Markdown 对输入、方法、输出和判分的描述。数据可读性、脚本执行结果和任务可解性由后续验证判断。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | 按提交读取提案 Markdown，按 TBS rubric 发布科学意见 | 真实网关联调 |
| /proposal-review | 按模型意见返修或分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 批准后调用默认分支的 node3、核对 Docker 报告、写回同一 PR 并验证新 SHA | 实现 CLI 与真实 Agent 由 #4 提供 |
| /pr-review | 当前提交的验证报告、实现 Agent 评审、普通模型试跑、领域和技术并审、终审、验收 Check | 真实名单和模型联调、环境版本登记 |

表格中的名称表示业务阶段。任务包人工验收由验证结果和 GitHub review 事件驱动；实际可输入的命令见下文。提案批准只记录科学提案的裁决。PR 上的独立 execution-checks 显示具体版本的运行验证结果。

PR 自动化的 Python 脚本位于 [`.github/scripts/`](.github/scripts)，由[提案科学评审](.github/workflows/proposal-review.yml)和[人工裁决](.github/workflows/proposal-decision.yml)等工作流调用。任务包的 Shell 静态检查位于 [`ci_checks/`](ci_checks)，供研究人员手动校准审核 Agent 的工具位于 [`tools/`](tools)。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。十份原样引入的静态检查见 [ci_checks](ci_checks)，上游许可证见 [LICENSE.tbs](LICENSE.tbs)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/author-fit.md` | 提案审核沿用上游 task-proposal.md 和 author-fit.md。实现评审属于后续验收 |
| `proposal-review.yml` | [proposal-review.yml](.github/workflows/proposal-review.yml) 监听 PR 更新或手动重试。合并本轮 Markdown，运行 rubric，发布科学意见，按档位通知作者返修或分派领域评审人 |
| `approve-proposal.yml`、`decline-proposal.yml` | [proposal-decision.yml](.github/workflows/proposal-decision.yml) 监听 PR 评论中的 `/proposal-approve`、`/proposal-revise`、`/proposal-decline`，核对评审人、版本和理由，记录裁决并回收本轮 review request。`/proposal-revise` 在同一 PR 返修，`/proposal-decline` 关闭 PR |
| `.github/reviewer-pool.yml` | 复用上游五个池字段。提案与任务包共用学科、领域后备和技术池，终审使用独立名单 |
| `.github/llm-config.yml` | 复用网关、`harbor_run`、`analyze`、`review` 等配置。Node 1 读取 `proposal_review` 与 `gateways`。实现审查读取 review，普通试跑读取 harbor_run；试跑归档按仓库的对象存储配置启用 |
| [`.github/actions/gateway-env/`](.github/actions/gateway-env) | Harbor 工作流可复用的组合 Action。根据网关、Agent 和模型准备 SDK 环境变量及 Harbor 启动参数。实现审查与普通试跑均调用它。提案审核按配置调用 Messages 或 Chat Completions，按步骤注入所选密钥。`lab` 的 Chat Completions 路由使用 terminus-2 和同一个临时凭证代理。 |
| [static-checks.yml](.github/workflows/static-checks.yml) | 实现写回后，检查必需文件及十项静态规则 |
| [validate-task-auto.yml](.github/workflows/validate-task-auto.yml)、[validate-task-report.yml](.github/workflows/validate-task-report.yml) | 静态检查通过后按任务声明执行 CPU/GPU Docker 验证。报告工作流在 PR 上更新结果 |
| [review.yml](.github/workflows/review.yml)、[run-trials.yml](.github/workflows/run-trials.yml) | 维护者分别用 `/review` 请求 rubric 审查、用 `/run` 请求普通试跑 |
| [run-oracle.yml](.github/workflows/run-oracle.yml) | 维护者可在 PR 单独评论 `/oracle` 或 `/oracle trials=3`。重放已批准的 CPU/GPU Docker 任务的参考解，按受检提交单独发布报告 |
| [static-checks-sweep.yml](.github/workflows/static-checks-sweep.yml) | main 的任务或检查规则变更时巡检已合并任务。规则表来自 static-checks.yml。也可从 Actions 手动运行，显式选择 `open_issue=true` 时同步跟踪 issue |
| `run-cheat-trials.yml` | 上游的对抗试跑入口，Sci2Env 尚未接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

工作流里可以直接找到 `bash "$SCRIPT_PATH" "$task_dir"`、`harbor check`、`harbor run` 和发布结果的步骤。提案来自同一 PR 的多份 Markdown，同 PR 返修、裁决版本核对和原生 review request 分派沿用本项目的实现。普通模型试跑使用 CPU 或 GPU Docker runner，模型和网关取自可信分支的配置。托管后端、Hub 上传和 hint 注入均未接入。

运行纯标准库脚本直接使用 `python3`。提案评审、评审人分派及部分静态检查需要 PyYAML，工作流用 `uv sync --locked` 安装一次，再用环境中的 `python3` 执行。Harbor 通过 `uv tool install` 安装，题面查重单独安装 scikit-learn。

### 任务包写回与运行验证

提案和任务包共用两个等待标签。提案已送领域评审时显示 `waiting on reviewer`，模型要求返修或领域评审人提交 **Request changes** 或 `/proposal-revise` 后显示 `waiting on author`。提案获批后保留 `proposal-approved ✅`，等待标签交给任务包评审；两名任务包评审人获邀后才再次显示 `waiting on reviewer`。上游表单可在初次提交时提供完整参考材料。实现阶段将环境或评分实现写回同一 PR，GitHub 发出 `pull_request.synchronize`，自动验证这一版。每次返修写回沿用相同入口。

1. [包检查工作流](.github/workflows/check-pr.yml) 先定位任务目录，再核对本次推送前后的提交。只有写回前已有有效批准、本次修改涉及任务运行文件，并且送审 Markdown 和引用的仓库图片仍与批准版本一致，才检查必需文件并执行十项静态规则，随后进入运行验证。写回可以涉及 `task.toml` 或 `environment/`、`tests/`、`solution/`、`data/`、`tools/` 中的运行文件。没有写回时停留在已批准状态。
2. Docker 任务在一次性 CPU 或 GPU runner 上进行题面文本查重、构建 solver 和 verifier 镜像，并用 Harbor 0.27.0 跑两次。Oracle 执行参考脚本，应取得标量 `reward=1`；Nop 不做操作，应取得 `reward=0`。读取每个 trial 的 `result.json`，执行异常或缺少 reward 都会失败。两个基线的端点要求允许将来普通模型试跑获得中间分。GPU runner 尚未配置时，报告提示缺少资源。TPU 和显式指定其他后端的任务单独标记。
3. [报告工作流](.github/workflows/validate-task-report.yml) 获取 GitHub 记录的步骤结果，核对 PR 当前提交，更新原 PR 中的验证报告和受检提交的 Check。需要用默认分支的最新规则复检时，维护者在 PR 评论 `/check`（仅静态检查）或 `/validate`（完整验证）。
4. 人工批准后，[Proposal implementation](.github/workflows/proposal-implement.yml) 在独立作业里复用平台的 Python 环境，直接运行默认分支的 [实现模块](docs/proposal-implement.md)，以裁决时的 PR head 为输入。生成步骤读取 Actions Variables `SCI2ENV_MODEL`、`SCI2ENV_MODEL_URL`、可选的 `SCI2ENV_MODEL_REVISION` 及 Secret `SCI2ENV_MODEL_KEY`。本仓库的 PR 工作分支支持自动写回；fork 作者可自行提交生成的实现。
5. 只有 Docker 的七项门禁和工作副本写入通过，才会将核对过的任务文件以新提交写回。并发推送使旧结果失效；相同产物不产生空提交。随后显式调用现有验证并传入写回 SHA。查看实现运行的 Summary 和 artifact 可定位缺失材料或工程故障。
6. 维护者可在原 PR 单独评论 `/proposal-implement`，或在默认分支运行 **Proposal implementation → Run workflow** 并填写 PR 号。

专家的参考解法是提案材料。hint 的来源、内容以及是否用于模型试跑仍待讨论。

### 用 GPU runner 运行 Harbor

任务作者在 `task.toml` 的 `[environment]` 或 `[verifier.environment]` 声明各自的设备。只要其中一端请求 GPU，完整验证、`/oracle` 和 `/run` 都选择 GPU runner。例如以下任务需要一张 A100 解题，verifier 使用 CPU。

```toml
[environment]
gpus = 1
gpu_types = ["A100"]
```

1. 管理员为仓库提供一次性 Linux NVIDIA Actions runner，每个作业独占一台虚机，作业结束后销毁。可使用 GitHub 托管 GPU runner 或 Lab 的隔离 GPU runner 池。Docker Compose 和 NVIDIA Container Toolkit 必须可用。使用自托管池时，开放 PR 能触发作业，runner 所在网络和工作区需与共享开发机隔离。
2. 在仓库 **Settings → Secrets and variables → Actions → Variables** 添加 `SCI2ENV_GPU_RUNNER`，值填 GitHub 实际可以调度的 runner 名称或唯一标签。当前实现配置一个 GPU 池。Harbor 的执行后端仍为 `docker`；`.github/llm-config.yml` 中的模型和网关独立配置。
3. 写回后自动验证，或由维护者评论 `/validate`。GPU 作业首先通过 Docker 内的 `nvidia-smi` 读取可见设备，核对任务要求的数量和可选型号，再构建镜像、运行 Oracle/Nop。缺少路由或设备不匹配不会获得本次验证成功。声明其他后端或 TPU 的任务仍需相应执行服务。
4. 当前提交通过验证后，维护者评论 `/run` 即可获得启用模型的逐次 reward。同一模型的多次 GPU 试跑串行使用该 runner。单独重放参考解用 `/oracle trials=3`。

### TBS 工作流对应关系

下表与上方已有文件对照表合读，以上游固定版本的 38 个 workflow 为范围。是否投入运行取决于实际 runner、网关和名单配置。

| 上游入口 | Sci2Env 的对应行为 |
| --- | --- |
| `auto-label-gpu`、`label-task-pr`、`task-pr-overview` | PR 创建或更新时识别 PR 类型；PR 差异涉及 `tasks/**/task.toml` 时按清单更新 GPU 标签，展示受检版本的材料目录；维护者可以用 `/overview` 刷新。普通框架 PR 可向 `infra_owners` 请求评审，该名单采用 YAML 多行列表。 |
| `validate-task`、`recheck-static` | `/validate` 重跑整套验证；`/check` 只重跑静态检查。两者复用写回时的工作流，固定同一提交。 |
| `checks-passed`、`review-labels-trigger`、`review-labels`、`reassign-reviewer` | 通过可信的评审事件同步标签及原生 review request；`/reassign` 复用现有分派入口。 |
| `task-fix-issue`、`infra-issue-owner`、`task-fix-pr-reviewers` | 修复 issue 回溯原题评审人，基础设施 issue 分给维护者；修复 PR 达到现有验收条件后，在当前池内优先邀请原领域和技术评审。 |
| `rubric-regression`、`rubric-eval` | 在 Sci2Env 的 `rubric-regression.yml` 中对**提案**样例做离线检查，并支持从默认分支手动开启在线校准。上游针对**任务实现**整套标注任务的批量判读仍待接。 |
| `verify-trials`、`analyze-trials` | 维护者通过 `/verify` 用当前 verifier 对原答卷复评，通过 `/analyze` 用原试跑版本的题面和 TBS rubric 分析轨迹。数据来源为已发布的私有对象存储归档。 |
| `allow-hosted`、`poll-hosted-runs`、`hub-access`、`notify-dashboard` | TBS 的远端作业、Hub 权限与外部看板。接入需选定对应服务、项目账号和回调地址。GPU Docker 试跑独立可用。 |
| `auto-trials-on-review-request` | 该版 TBS 自身关闭了评审请求自动派发试跑。Sci2Env 用显式 `/run` 启动模型任务。 |
| `run-cheat-trials`、`fortify-task` | 上游的对抗试跑和自动修改验收逻辑未移植。Sci2Env 已执行 Nop 基线；科学负例需要另有已知预期结果的样例。 |
| `authorship-check`、`canary`、`lite`、`update-citation`、`update-task-counts` | 分别依赖外部作者检测服务、公开基准污染标记、独立 Lite 数据集、版本 DOI、发布统计目标。接入时需要配置 Sci2Env 自己的服务和发布约定。 |

### 任务包人工评审和终审

维护者在 [.github/reviewer-pool.yml](.github/reviewer-pool.yml) 配置实际 GitHub 用户名。领域、技术、终审分别需要能接受该仓库 review request 的不同人员，PR 作者会被排除。提案阶段的负责人可以在任务包阶段再次担任领域评审。领域池排除不合适人选后为空时，依次尝试领域后备池和技术池。分派优先选待审任务少的人，只统计开放 PR 当前的个人 review request，每人每条 PR 计一次。相同负载按用户名排序。

1. 提案获批、PR 处于 Ready 状态、当前提交的静态检查和执行验证都通过后，同时邀请领域和技术评审。PR 评论中的 Reviewer slots 记录三项职责。名单缺失时，补充名单后可从 **PR status and reviewer assignment → Run workflow** 重试。
2. 两位评审人分别使用 GitHub 原生 **Approve** 或 **Request changes**。在同一轮任务包评审中，每个角色按现任评审人的最近一次有效决定计票。作者推送返修后，已批准角色的通过标签保留，新提交重新做自动检查。例如技术评审要求修改 Dockerfile，检查通过后会重新请求技术评审，领域评审此前的批准继续有效。评审被撤销或评审人换人时，工作流按当前分派和原生评审记录重新核对。重新送审提案或将 PR 转回草稿再转为 Ready 会开启新一轮。
3. 两个角色都已批准、当前提交的检查通过后邀请终审人。终审人批准当前提交后，`scientific-pr-review` Check 成功，由维护者决定合并。维护者可评论 `/reassign technical @login`、`/reassign domain`、`/reassign @login` 调整分派；单独 `/reassign` 为尚未作出决定的并行角色换人。点名的接替者须在对应池中。若用 GitHub 规则强制合并条件，可要求验收 Check，并核对规则的适用范围及“新推送后撤销旧批准”设置。

[checks-passed.yml](.github/workflows/checks-passed.yml) 在自动检查结束后汇总当前提交的静态检查、实现评审和执行验证，更新同一条 PR 状态评论。报告工作流写入受检提交后，用 PR 编号刷新汇总。提案获批、PR 已 Ready 且静态与执行两项检查通过后，首次并行分派领域和技术评审人。实现评审供人工参考。旧提交若只有执行结果，可用 `/check` 补记静态结果。[review-labels.yml](.github/workflows/review-labels.yml) 从原生 review 更新角色标签、终审邀请和人工验收 check。[reassign-reviewer.yml](.github/workflows/reassign-reviewer.yml) 单独处理换人命令。

### Agent 怎么参与验收

在同一条 PR 中，具有仓库写权限的维护者可单独评论以下命令。工作流从默认分支读取配置，固定受评提交。模型结果作为参考意见，人工审批独立进行。

| 命令 | 输入与行为 | 在哪里配置 |
| --- | --- | --- |
| [`/review`](.github/workflows/review.yml) | 提案已批准且含任务包配置。Harbor 在独立评审环境中读取任务包，按 rubric 输出逐项 pass、fail 或 not_applicable，并附理由。 | `review.agent`、`review.model`、`review.llm_provider`、可选 `review.kwargs` |
| [`/run`](.github/workflows/run-trials.yml) | 当前提交已通过 CPU/GPU Docker 验证。对每个启用的模型运行配置的次数，回写各次实际 reward。含自定义 Compose 的试跑等待专用 runner。 | `harbor_run.agents[].run`、`harbor_run.trials`；普通试跑使用 TBS 的临时 key proxy，支持 direct 及使用 terminus-2 的 OpenAI 兼容网关 |

配置文件为 [.github/llm-config.yml](.github/llm-config.yml)。将模型名改为账号已开通的部署，并在 GitHub Actions Secrets 中设置对应凭证。例如 direct 的 codex 用 `OPENAI_API_KEY`，claude-code 用 `ANTHROPIC_API_KEY`。实验室、Moonshot 等 Chat Completions 网关可以配置 `agent: terminus-2`、`model: openai/<部署名>` 和对应的 `llm_provider`，代理从该网关的 `base_url` 和 `api_key_secret` 取配置。现有模型条目是配置示例，一次 `/run` 会启动所有标记为 `run: true` 的组合。普通试跑不注入 hint。带提示试跑是否开设、提示如何提供，仍待讨论。

[实现 rubric](rubrics/task-implementation.toml) 保留 TBS 的科学性、可解性、可重复性、判分与隔离等检查。学科以 Sci2Env 的任务路径为准；专家 Markdown 可以提供解法、难度与判分说明；资源按任务需要判断；允许科学任务分项给分；CTRF 可选。没有要求上游的 Hub 命名、统一八小时时限或 hint 格式。

### 对象存储、轨迹分析与复评

在仓库 **Settings → Secrets and variables → Actions** 配置以下项。未设置 `SCI2ENV_TRIAL_STORE` 时，`/run` 继续发布 reward 摘要；历史试跑只有在当时已归档时才能重放。

| 类型 | 名称 | 用途 |
| --- | --- | --- |
| Variable | `SCI2ENV_TRIAL_STORE` | 专用于此仓库的私有 S3 前缀，如 `s3://<bucket>/sci2env`。设置后从下一次完整 `/run` 开始归档。 |
| Variable | `SCI2ENV_S3_ENDPOINT`、`SCI2ENV_S3_REGION` | Lab S3 兼容服务的 HTTPS endpoint 和签名 region；标准 AWS endpoint 可省略，region 默认 `us-east-1`。 |
| Secret | `SCI2ENV_S3_WRITE_KEY_ID`、`SCI2ENV_S3_WRITE_SECRET` | 向前缀内的 job、manifest 和复评报告写入对象。大文件上传使用 AWS CLI 的分片传输，按存储服务配置对应权限。 |
| Secret | `SCI2ENV_S3_READ_KEY_ID`、`SCI2ENV_S3_READ_SECRET` | 按已知 key 读取 manifest 和原始 job。短期凭证另外设置对应的 `SCI2ENV_S3_WRITE_TOKEN` 或 `SCI2ENV_S3_READ_TOKEN`。 |
| Variable | `SCI2ENV_CPU_RUNNER`、`SCI2ENV_GPU_RUNNER` | CPU 试跑和归档读写默认在 ubuntu-latest 上执行。若 endpoint 在内网，指定可达的隔离 CPU/GPU runner。涉及存储的 runner 需有 AWS CLI（`aws`）；执行 Harbor 的 runner 还需 Docker Compose。 |

`/run` 先清理凭证，再将每个模型的完整 Harbor job（含空目录）分别压缩到 `runs/<run_id>/<attempt>/jobs/<index>.tar.gz`。所有模型的上传回执齐备后才写同级 `manifest.json`，记录任务、PR、原始 SHA、模型与 SHA-256。GitHub 只保存索引提示、回执与结果摘要。上游脱敏器对超过 1 GiB 的单个文件跳过扫描；Sci2Env 遇到该情况或需修改科学答卷才能脱敏时将本次归档标为失败。需要复评的科学输出须在任务中声明并由 Harbor 收集进 artifacts。大型只读输入宜引用固定版本，更新数据时同步提交其版本标识。

维护者在同一 PR 评论 `/analyze` 或 `/verify`，默认使用最新已归档 run 的最新已发布 attempt，也可以指定 `/verify run_id=123 attempt=2`。两个入口都会核对来源 PR、下载校验和。前者在原版本题面上运行 `analyze` 配置的模型并使用 TBS `rubrics/trial-analysis.toml`；选择能处理该批轨迹的模型服务。后者要求当前版本有有效提案批准，使用该版本的独立 verifier。题面、环境、模型可见数据、工具或 solver 配置已改变时需要重新 `/run`。每个模型的 JSON 报告存放在源 run 前缀的 `<analyze或verify>/<报告run_id>/<报告attempt>/<index>.json` 下。归档失败后再次评论 `/run` 或重跑全部作业来生成完整的新 attempt。

### 本地评审与校准

提案审核从 `.github/llm-config.yml` 的 `proposal_review.model` 和 `llm_provider` 读取默认值。单次本地测试可用 `--model` 选择同一网关下的另一模型。Actions 手动重试只需要 PR 编号，与该 PR 的常规审核使用相同配置。

**用 ECNU 测试。** 在仓库根目录的 Bash 或 zsh 执行下列命令。`read` 等待输入密钥，按回车后继续。将 `proposal.md` 替换为要测试的 Markdown 文件。

```sh
export SCI2ENV_MODEL_URL=https://chat.ecnu.edu.cn/open/api/v1/chat/completions
export SCI2ENV_MODEL=ecnu-max
read -rs SCI2ENV_MODEL_KEY
export SCI2ENV_MODEL_KEY
uv run --locked ci_checks/rubric_review.py --model ecnu-max --author-fit proposal.md
uv run --locked python -m tools.proposal_eval --live
unset SCI2ENV_MODEL_KEY
```

评审命令接受 Markdown 文件或任务目录，自动从正文识别图片。传入任务目录时会一并评审配套 Markdown，每张图相对于引用它的文件解析。`--author-fit` 开启独立的作者评审；不带该选项时仅运行科学评审。命令将结果 JSON 写到标准输出。校准命令使用仓库自带的变星周期与开放式问题两个样例，逐题打印预期和实际档位，有偏差时返回非零。去掉 `--live` 可离线检查样例格式。若要同时查看作者匹配度与利益冲突披露，在提案 Markdown 中提供 `## Author Information` 章节。

**在 GitHub 上联调。** 在测试仓库的 **Settings → Secrets and variables → Actions** 配置 `SCI2ENV_MODEL_KEY`。端点和模型已在 YAML 中设定；需要覆盖默认值时才配置 `SCI2ENV_MODEL_URL` 和 `SCI2ENV_MODEL`。ECNU 测试使用完整的 Chat Completions URL；自托管 Messages 服务可填写以 `/v1/messages` 结尾的完整端点并使用同一 Secret 名。新开一条只含模拟材料的任务 PR，例如 `tasks/physical-sciences/astronomy/demo/instruction.md`，或在 **Actions → Proposal review → Run workflow** 指定现有测试 PR 编号。已完成的同一版评审会复用；要测新一轮可更新该任务的 Markdown。要验证原生 review request，还需在对应学科的评审池中填入一名有仓库访问权、且与 PR 作者不同的评审人。

在 PR 评论中核对模型建议、理由、作者匹配度、利益冲突披露、可展开的完整评审和模型名。科学结论决定分派或返修，作者匹配度和披露仅供人工参考。每轮保留独立记录，送审后可在 Reviewers 中看到请求。

## 本地复现

在 PR 对应的合并结果或已跟进 main 的任务分支运行：

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests
```

[PR 工作流](.github/workflows/check-pr.yml) 直接从 Git diff 识别任务目录。纯提案只校验原稿和目录。获批提案收到实现写回时，工作流先校验任务包必需文件，再把目录传给十个 Shell 检查。在本地复现某一项时，把输出的目录作为参数，例如：

```sh
bash ci_checks/check-separate-verifier.sh tasks/mathematical-and-physical-sciences/astronomy/orbit
```

审核代码来自默认分支。PR 中的 Markdown 只作为模型输入，人工裁决前核对送审版本。
