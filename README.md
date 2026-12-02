# Sci2Env

Sci2Env 通过 GitHub Actions 管理科研任务提案、人工评审和任务包检查。上游以专家账号创建 PR，题面放在 `tasks/<domain>/<field>/<task>/instruction.md`。

## 提案如何评审

1. 提案工作流在 PR 的草稿阶段响应创建、推送和重开事件。它按事件锁定的提交读取非空的 `instruction.md`，并附上同一任务目录下的其余 Markdown（例如参考方法、评分说明）。正文中的链接作为文本保留。
2. 模型按 [TBS 提案 rubric](rubrics/task-proposal.md) 给出五档科学意见。若提案含有 `## Author Information`，科学评审会移除该章节，并使用 [作者匹配 rubric](rubrics/author-fit.md) 单独给出参考意见。
3. 工作流在 PR 留下本轮模型意见并分派独立领域评审人。五档意见均交给人工裁决。评审人在评论首行回复送审通知中的 `/approve`、`/revise` 或 `/decline` 命令，下一行写明理由。
4. 专家在同一 PR 修改提案 Markdown 后进入新一轮。旧版本的审批命令无法批准改过的正文。重复事件、仅修改二进制附件或任务外文件时复用当前评审；模型部署或审核标准变更后重新评审。维护者可以从 **Proposal and human review → Run workflow** 重试失败的审核。

PR 侧栏的 Labels 显示当前提案版本的人工裁决。评审人批准后显示 `proposal-approved ✅`，拒绝后显示 `proposal-declined ❌`。工作流首次使用时创建相应的仓库标签。返修或修改已评审的 Markdown 后清除旧标签，只改构建文件可沿用原裁决。PR 评论保留每轮的提交版本、理由和评审记录。

### 维护者配置

- [评审人名单](.github/reviewer-pool.yml) 按征集表的 8 个一级大类分组，列出 50 个二级学科。中文注释对应原名，英文键用于任务路径和 Node 2 分派。维护者在 `reviewers_by_field` 中按任务的 field 填写 GitHub 用户名，例如 `astronomy: [alice, bob]`。排除作者后如无合适人选，使用 `reviewers_domain_backup`。原来的 Actions Variables `SCI2ENV_REVIEWERS_BY_FIELD`、`SCI2ENV_REVIEWERS` 有值时，优先使用原名单。
- [模型配置](.github/llm-config.yml) 供 Node 1 科学审核和本地校准共用。在 `gateways.lab.base_url` 填写实验室网关的 API 根地址，在 `proposal_review.model` 填写实际部署的模型。选择其他兼容网关时，填 `proposal_review.llm_provider` 并配置该网关条目指定的 Actions Secret。当前 Node 1 使用 Chat Completions。旧版完整端点覆盖 `SCI2ENV_MODEL_URL` 配合 `SCI2ENV_MODEL_KEY` 优先使用；`SCI2ENV_MODEL` 和 `SCI2ENV_MODEL_REVISION` 仍可覆盖模型名和部署版本。线上工作流从默认分支读取这两份 YAML。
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

可以同时提交数据、工具和脚本，供后续构建和验收使用。提案评审核对 Markdown 对输入、方法、输出和判分的描述。数据可读性、脚本执行结果和任务可解性由后续验证判断。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | 按提交读取提案 Markdown，按 TBS rubric 发布科学意见 | 真实网关联调 |
| /proposal-review | 科学意见发布后分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 同一 PR 静态检查，获批任务包写回后的 CPU Docker 构建及 Harbor Oracle/Nop | 实现 Agent 自动生成并写回任务包 |
| /pr-review | 验证报告回写原 PR，GitHub 原生人工 review | 评审命令、Agent 评审、模型试跑、双审合并门禁与版本登记 |

后两个斜线命令为预留入口。提案批准只记录科学提案的裁决。PR 上的独立 execution-checks 显示具体版本的运行验证结果。

PR 自动化的 Python 脚本位于 [`.github/scripts/`](.github/scripts)，由 [提案审核 workflow](.github/workflows/proposal-review.yml) 调用。任务包的 Shell 静态检查位于 [`ci_checks/`](ci_checks)，供研究人员手动校准审核 Agent 的工具位于 [`tools/`](tools)。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。八份原样引入的检查脚本和上游许可证见 [ci_checks](ci_checks)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/author-fit.md` | 提案审核沿用上游 task-proposal.md 和 author-fit.md。实现评审属于后续验收 |
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库通过 PR 事件、自动分派和评审人评论串联 |
| `.github/reviewer-pool.yml` | 复用上游五个池字段。Node 2 使用学科与领域后备名单。技术评审、终审与基础设施负责人预留给后续工作流 |
| `.github/llm-config.yml` | 复用网关、`harbor_run`、`analyze`、`review` 等配置。Node 1 读取 `proposal_review` 与 `gateways`。Harbor 试跑和 Hub 上传仍待接入 |
| [`.github/actions/gateway-env/`](.github/actions/gateway-env) | Harbor 工作流可复用的组合 Action。根据网关、Agent 和模型准备 SDK 环境变量及 Harbor 启动参数。目前尚无试跑 workflow 调用它。提案审核直接请求 Chat Completions，按步骤注入所选密钥。`lab` 是提案审核支持的网关，上游组合 Action 尚未定义它的路由。 |
| `validate-task-auto.yml`、`validate-task-report.yml`、`run-trials.yml`、`run-cheat-trials.yml` | 前两项已接入只读 CPU Docker 验证和 PR 报告。模型试跑待接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

### 任务包写回与运行验证

专家提交材料后，人工评审只更新提案裁决和标签。上游表单可在初次提交时提供完整参考材料。实现阶段将环境或评分实现写回同一 PR，GitHub 发出 `pull_request.synchronize`，自动验证这一版。每次返修写回沿用相同入口。

1. [包检查工作流](.github/workflows/check-pr.yml) 先检查目录和八项静态规则，再核对本次推送前后的提交。只有写回前已有有效批准、本次修改涉及任务运行文件，并且送审 Markdown 仍与批准版本一致，才启动运行验证。写回可以涉及 `task.toml` 或 `environment/`、`tests/`、`solution/`、`data/`、`tools/` 中的运行文件。没有写回时停留在已批准状态。
2. CPU Docker 任务在一次性 GitHub runner 上进行题面文本查重、构建 solver 和 verifier 镜像，并用 Harbor 0.27.0 跑两次。Oracle 执行参考脚本，应取得标量 `reward=1`；Nop 不做操作，应取得 `reward=0`。读取每个 trial 的 `result.json`，执行异常或缺少 reward 都会失败。两个基线的端点要求允许将来普通模型试跑获得中间分。GPU、TPU 和其他后端在报告中标为需要专用 runner。
3. [报告工作流](.github/workflows/validate-task-report.yml) 获取 GitHub 记录的步骤结果，核对 PR 当前提交，更新原 PR 中的验证报告和受检提交的 Check。需要重试同一写回时，用 Actions 的 **Re-run all jobs**。
4. 目前可由有权限的人将实现提交推到该 PR 分支。接入实现 Agent 时，可用具有分支写权限的 GitHub App 推送，继续走同一入口。GitHub 对工作流使用内置 `GITHUB_TOKEN` 更新 PR 产生的后续运行要求人工放行。[GitHub 触发规则](https://docs.github.com/en/actions/concepts/security/github_token)

专家的参考解法是提案材料。hint 的来源、内容以及是否用于模型试跑仍待讨论。

### 本地评审与校准

使用同一模型配置和 rubric 评审本地 Markdown 文件：

```sh
uv run --locked python ci_checks/rubric_review.py proposal.md
uv run --locked python -m tools.proposal_eval
uv run --locked python -m tools.proposal_eval --live
```

第一条调用模型评审正文。后两条分别离线检查校准样例、用实际网关比对示范标签。

## 本地复现

在 PR 对应的合并结果或已跟进 main 的任务分支运行：

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests
```

[PR 工作流](.github/workflows/check-pr.yml) 直接从 Git diff 识别任务目录。纯提案只校验原稿和目录。变更涉及三个构建配置文件之一，或任务已有 `task.toml` 时，工作流先校验任务包必需文件，再把目录传给八个 Shell 检查。在本地复现某一项时，把输出的目录作为参数，例如：

```sh
bash ci_checks/check-separate-verifier.sh tasks/mathematical-and-physical-sciences/astronomy/orbit
```

审核代码来自默认分支。PR 中的 Markdown 只作为模型输入，人工裁决前核对送审版本。
