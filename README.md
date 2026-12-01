# Sci2Env

用一条 PR 把专家原创的科研提案迭代成可验证的 Harbor 任务。GitHub Actions 负责协作和检查，Python 工具使用 uv 管理。

## 审核入口

Sci2Env 接收已经创建、目标为默认分支的 PR。上游负责接收表单、整理专家材料，并以专家的 GitHub 身份创建 PR。仓库交接输入是一条 PR，其中包含一道题的 `tasks/<domain>/<field>/<task-name>/` 目录。

1. `check-trigger` 核对目标分支和提交。当前提案审核接受处于草稿状态的开放 PR，区分材料审核与人工裁决。专家推送修订后，GitHub 自动触发新一轮预检。
2. `inspect` 只读检查该版本的材料，生成 `materials.json`。可信脚本来自默认分支，提交的工具样例在隔离容器内执行。
3. `proposal` 读取既有评审记录，按需调用 Review Agent。`Format and post comment` 步骤发布版本、审核意见和送审通知。相同材料的重复事件复用本轮结论，历史版本留在原 PR。
4. 获派评审人按送审评论中的版本回复 `/approve`、`/revise` 或 `/decline`，下一行写理由。人工裁决走评论路径，不调用模型。

维护者可在 Actions 的 **Proposal and human review → Run workflow** 中从默认分支运行，填写 `pr_number` 重新检查指定 PR。此入口可重试网关失败或重新评估仍待补材料的初稿；同一版已分派或已有人工裁决的记录会保留。

Node 1 实际发送给模型的科学审核标准是 [TBS 的完整原文](rubrics/task-proposal.md)，固定自上游提交 `3a89611`，许可证见 [LICENSE.tbs](ci_checks/LICENSE.tbs)。模型按原模板复述问题、分析七项标准的正反依据，并给出五档结论和理由。[Sci2Env 材料补充](rubrics/proposal-materials.md) 单独规定数据、工具、参考方法与计算条件的证据。科学意见为 Accept、Strong Accept 或 Uncertain 且材料核验通过时自动进入人工评审。Uncertain 表示该科学问题需要领域专家裁决。Reject、Strong Reject 或材料有阻塞时，意见回到原 PR。改 rubric 或模型配置后，在下一次有效的 PR 事件重新检查；已送审的旧配置不能直接批准。配置变更本身不会批量扫描现有 PR。若网关沿用同一模型别名，请维护者同步更新模型配置的 `model_revision` 或其覆盖变量 `SCI2ENV_MODEL_REVISION` 以标识部署版本。

### 维护者配置

- [评审人名单](.github/reviewer-pool.yml) 按征集表的 8 个一级大类分组，列出 50 个二级学科。中文注释对应原名，英文键用于任务路径和 Node 2 分派。维护者在 `reviewers_by_field` 中按任务的 field 填写 GitHub 用户名，例如 `astronomy: [alice, bob]`。排除作者后如无合适人选，使用 `reviewers_domain_backup`。原来的 Actions Variables `SCI2ENV_REVIEWERS_BY_FIELD`、`SCI2ENV_REVIEWERS` 有值时，优先使用原名单。
- [模型配置](.github/llm-config.yml) 供 Node 1 科学审核和本地校准共用。在 `gateways.lab.base_url` 填写实验室网关的 API 根地址，在 `proposal_review.model` 填写实际部署的模型。选择其他兼容网关时，填 `proposal_review.llm_provider` 并配置该网关条目指定的 Actions Secret。当前 Node 1 使用 Chat Completions。旧版完整端点覆盖 `SCI2ENV_MODEL_URL` 配合 `SCI2ENV_MODEL_KEY` 优先使用；`SCI2ENV_MODEL` 和 `SCI2ENV_MODEL_REVISION` 仍可覆盖模型名和部署版本。线上工作流从默认分支读取这两份 YAML。
- [判分负例试验提示词](.github/hack-trial-prompt.md) 供 Node 4 验证已知错误的科学输出是否得到预期扣分。目前可由评审人手动使用，自动 rollout 待接入。

模型读取材料目录的文本节选、清单、数据样例检查及工具试跑结论。各项材料核验须给出文件依据。材料预检无阻塞且 Agent 自检通过后自动送审。缺网关、模型调用失败或材料需修订时均不会分派。公开仓库的外部非协作者需要授权才能获得模型自检。

### 材料放在哪里

以河流裁弯事件目录任务为例，根据表单材料自动创建的初始 PR 可以包含以下材料。文件名为示例，参考方法和评分标准可提交文档或已有脚本。

```text
tasks/earth-sciences/geography/river-cutoff-catalogue/
├── instruction.md                  # 专家题面，也接受 instruction.docx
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
└── authoring/                      # 可选，hint.md、provenance/、evidence/
```

题面引用实际输入路径；专家答案和评分参考值保存在相应的参考材料中。受限材料的摘录须获准发往所配模型网关。送审记录使用 Git 提交 SHA。后续提交若改动本题的专家材料，就重新送审。仅修改任务外文件或本题的 `task.toml`、`environment/Dockerfile`、`tests/Dockerfile` 时，沿用原评审。预检证据或审核配置变化也会触发复审。

- 数据预检会在小样例上检查 CSV/TSV、JSON/JSONL、FITS 和 NumPy（本地 NPY/NPZ）文件。报告说明读了哪些列、记录或数组头。完整性、科学标注正确性和全量解题在后续验证。
- 大文件可列入 data/download.md，或提案的“数据集”小节；公开 HTTPS 来源及跳转目标由维护者在 SCI2ENV_DATA_HOSTS 配置。对允许的来源做有限读取和格式探测。私有对象、登录页面或尚未支持的格式，需要接入读取器或补交获授权的可核验样例，不能据链接认定可用。
- 提交了工具时，可在 tools/README.md 的“## 调用示例”下给出 sh 代码块，在“## 预期输出”下给出 text 代码块，平台逐字比较标准输出；也可以随附 tools/smoke.sh 断言结果。工程人员可协助整理已有 CLI/MCP 示例。预检在无网络、受资源限制的临时 Docker 容器中执行，只读挂载 tools 和 data。基础镜像为 python:3.12-slim，维护者可在 SCI2ENV_SMOKE_IMAGE 设置已含科研依赖的镜像。仅有文档或尚无可执行样例时会要求补充。
- 短期 Actions artifact proposal-materials 保存本次预检的清单、有限文本节选与结论；PR 中保留专家可见的反馈和版本记录。模型不会直接取得存储或工具凭据。

## Node 1 需求：专家材料审查与只读试跑

Node 1 从以专家账号创建的 PR 开始，到某一版科研材料具备人工评审条件为止。专家可先提交已有材料，在同一 PR 内逐次补齐。专家负责原创题面、科学定义、参考方法和验收口径；Review Agent 只读审查本次提交，按需试跑已有工具，并反馈证据与缺口；Node 2 的独立领域评审人负责人工裁决。

| 场景 | Node 1 应具备的能力 | 应留下的证据 |
| --- | --- | --- |
| 主动读文件 | Review Agent 可以列出当前提交的任务文件、搜索文本、按行读取，沿题面引用追查数据说明、参考解和评分脚本。 | 引用实际文件、行号或数据字段，注明抽样和截断范围。 |
| 核验数据 | 核对数据来源、版本、可读性、字段、单位及输入与参考输出的对应关系。常见格式用受控解析器抽样；需要运行专家的加载脚本、解码器或生成程序时使用沙箱。 | 记录读了哪份数据、哪些字段或数组，标明未覆盖的部分和阻塞原因。 |
| 只读试跑工具 | 按专家提供的入口和样例，在隔离环境中验证该提交的 CLI、脚本或 MCP 工具。任务文件只读；临时输出写入沙箱的临时目录，随沙箱回收。 | 在 PR 记录提交 SHA、工具路径、调用、样例、预期结果和核验结论。缺少入口或试跑失败时，标明阻塞位置，请提交方补充或修订。 |
| 审查科学设计 | 依据 TBS 提案 rubric，将题面、数据、专家 Solution 和评分说明交叉核对。专家 Solution 可作为 hint；本阶段记录前沿模型结合 hint 可解的依据，整题 rollout 留到环境验收。 | 记录科学审核意见，区分实测结果、基于材料的判断和需要领域专家裁决的疑点。 |

**送交 Node 2。** 材料归属到明确的任务路径和提交 SHA。评审人应能从 PR 找到本版专家原稿、该提交的数据与工具检查结果、TBS 科学审核意见及待裁决问题。缺少必要输入、工具无法调用或科学口径需要作者补充时，在原 PR 给出具体问题，修订后重新核验。材料齐全而科学判断为 `Uncertain` 时，连同分歧依据交给 Node 2。

**验收例。** 专家提交光变曲线、校准脚本和评分说明。若校准脚本附有可执行样例，按原样试跑并核对其输出。若现有材料无法复现调用，Agent 应说明缺少哪个入口、输入或预期结果。提交方在同一 PR 补充后，按新 SHA 重新核验。若脚本提供两种校准方法，且选择会改变参考周期，Agent 应指出两种方法的位置和影响，请专家明确科学口径。评审人应能看出哪项调用已经跑通、哪项科学判断仍待确认。

**实现状态。** 当前已有按提交生成材料报告、数据抽样、预定义工具样例的 Docker 试跑、基于报告的模型审核和人工分派。待实现的是 Agent 主动调用只读文件工具、按需发起隔离试跑并引用试跑证据。需求已确定为按需隔离执行，沙箱承载方式（临时 Docker、E2B 或 Lab 服务）待选型。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | PR 事件自动登记、按材料版本自检、数据抽样、工具冒烟、逐项反馈 | 主动读文件、按需发起只读试跑并回传证据、私有存储适配 |
| /proposal-review | 自检通过后自动分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 在同一 PR 对任务包自动运行文件与 TBS 静态检查 | 实现命令、获批版本核验、Agent 写包、镜像构建、oracle/Nop |
| /pr-review | 复用原 PR 转 Ready 与 GitHub 原生人工 review | 评审命令、Agent 评审、盲测/hint 试跑、双审合并门禁与版本登记 |

后两个斜线命令为预留入口。提案批准只记录科学提案的裁决。当前 CI 绿色只表示所列文件与静态检查通过。

PR 自动化的 Python 脚本位于 [`.github/scripts/`](.github/scripts)，由 [提案审核 workflow](.github/workflows/proposal-review.yml) 调用。任务包的 Shell 静态检查位于 [`ci_checks/`](ci_checks)，供研究人员手动校准审核 Agent 的工具位于 [`tools/`](tools)。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。八份原样引入的检查脚本和上游许可证见 [ci_checks](ci_checks)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/task-implementation.toml` | Node 1 加载完整上游 Markdown 和独立的项目材料补充。实现 rubric 留给 Node 4 |
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库通过 PR 事件、自动分派和评审人评论串联 |
| `.github/reviewer-pool.yml` | 复用上游五个池字段。Node 2 使用学科与领域后备名单。技术评审、终审与基础设施负责人预留给后续工作流 |
| `.github/llm-config.yml` | 复用网关、`harbor_run`、`analyze`、`review` 等配置。Node 1 读取 `proposal_review` 与 `gateways`。Harbor 试跑和 Hub 上传仍待接入 |
| [`.github/actions/gateway-env/`](.github/actions/gateway-env) | Harbor 工作流可复用的组合 Action。根据网关、Agent 和模型准备 SDK 环境变量及 Harbor 启动参数。目前尚无试跑 workflow 调用它。提案审核直接请求 Chat Completions，按步骤注入所选密钥。`lab` 是提案审核支持的网关，上游组合 Action 尚未定义它的路由。 |
| `validate-task-auto.yml`、`validate-task-report.yml`、`run-trials.yml`、`run-cheat-trials.yml` | 参考只读执行与可信结果回写分离的思路。待确定 Lab 构建、沙箱、模型网关与费用额度后接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

### 校准提案审核 Agent

[回归样例](tests/fixtures/proposal-eval.json) 使用同一个变星测周期提案，覆盖材料齐全、数据为空、专用工具缺少调用、判分单位冲突。当前标签是合成示范。领域专家可提供经授权的材料预检快照，独立标注总体 pass/revise 及关注维度，再按样例结构加入；标签不会发给模型。

```sh
uv run --locked python -m tools.proposal_eval
uv run --locked python -m tools.proposal_eval --live
```

第一条离线校验样例。第二条需配置与 Actions 相同的模型环境变量，主动调用生产审核器，比对整体和分维度结果，报告漏退与误退。有标签分歧时返回非零；网关失败会报错。日常提案不会触发这组批量调用。这一做法借鉴 TBS 的 `tools/rubric-tuning` 和 `tools/rubric-regression`，评测对象是 Sci2Env 的材料预检报告。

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

材料预检使用独立只读 job、固定提交并隔离试跑；回写 job 仅执行默认分支代码；静态检查使用只读权限，不运行题目提交的 Dockerfile、solution 或 verifier。
