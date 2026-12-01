# Sci2Env

用一条 Draft PR 把专家原创的科研提案迭代成可验证的 Harbor 任务。GitHub Actions 负责协作和检查，Python 工具使用 uv 管理。

## 提交第一道题

1. 从 main 建分支，复制 [提案模板](templates/proposal.md) 到 `proposals/<task-id>/proposal.md`。任务 ID 使用小写英文、数字和连字符。将专家原稿提交为第一个 commit，打开 **Draft PR**。大数据和专家 Solution 使用受控、带版本的材料引用。
2. 在 PR 描述的“科学领域”填入研究方向。开 Draft PR 后，Action 自动登记专家原稿。提案目录中的数据、工具、Solution 或正文变更都会产生新记录；只改实现文件会沿用该版提案反馈。配置模型网关后，Agent 在 PR 留下自检问题，专家自行修订原稿。
3. 阅读当前版本的反馈后，PR 提交人在描述里勾选 **确认送审**。系统固定该版提案，按科学领域从独立评审人名单中自动选人，并在 PR 通知对方。提交人无需输入节点名或选择评审账号。已有 PR 可在描述中加一行 `- [ ] 确认送审`。
4. 获派评审人在评论首行写 `/approve <送审 SHA>`、`/revise <送审 SHA>` 或 `/decline <送审 SHA>`，下一行写理由。返修后在原 PR 看新反馈，取消勾选再勾选即可重新送审。提案内容变化会使旧版送审决定无法用于新稿。
5. 获批后在同一分支的 `tasks/<task-id>/` 开发。任务包变动会触发八项上游静态检查。专家确认后将原 PR 转 Ready，由维护者组织最终验收。

### Node 1 的触发时机

| 事件 | GitHub Actions 会做什么 |
| --- | --- |
| 向默认分支打开、重开 Draft PR，或把 PR 转回 Draft | 读取一个任务的整个提案目录，保存该提交的材料预检报告。原创提案已有内容、模型已配置且调用获准时，Agent 给出带文件依据的八项反馈。 |
| 向 Draft PR 推送提交 | 重跑材料预检。提案目录、预检证据、审核标准和模型配置均相同时，复用本轮反馈；有变化时重新登记并自检。数据链接的可读性变化也可能触发新反馈。 |
| 普通编辑 Draft PR 标题或描述 | 当前工作流会启动材料预检，普通编辑不会触发模型调用或分派。 |
| 作者在 PR 描述中把「确认送审」从未勾选改为勾选 | 再核验当前版本。已有通过反馈、没有预检问题且有独立评审人时，转 Node 2 并在 PR 评论中通知评审人。如果这次才首次得到新版反馈，作者须读完后取消勾选再勾选。 |
| 评审人按送审评论中的指令回复 | 进入 Node 2 人工裁决。同一提交重新送审时，指令还包含轮次，如 `/approve <SHA> r2`，旧轮次的指令不能批准新轮次。 |

审核标准见 [Node 1 rubric](rubrics/task-proposal.toml)。Agent 核对科研真实性、难度、交付物、参考方法、评分依据、数据、工具和计算条件。每项须指出来源，要求返修时还须说明专家应补什么。改 rubric 或模型配置后，在下一次有效的 Draft PR 事件重新检查；已送审的旧配置不能直接批准。配置变更本身不会批量扫描现有 PR。若网关沿用同一模型别名，请维护者同步更新 `SCI2ENV_MODEL_REVISION` 以标识部署版本。

### 维护者配置

在仓库 Actions Variables 中设置 `SCI2ENV_REVIEWERS_BY_FIELD`，例如 `{"天文":["alice","bob"],"材料":["chen"]}`。这些是配置示例，请替换成真实评审人。可用 `"*"` 声明通用评审组。未设置分领域名单时兼容原变量 `SCI2ENV_REVIEWERS`（空格或逗号分隔）。系统排除 PR 提交人，按 PR 编号在合资格的人选间轮转，返修时优先沿用原评审人。名单为空时在 PR 提示维护者处理。

自检使用维护者指定的兼容 Chat Completions 的网关。配置变量 `SCI2ENV_MODEL_URL`（完整 completions 端点）、`SCI2ENV_MODEL`（模型名），需要认证时设置 Actions Secret `SCI2ENV_MODEL_KEY`。模型读取材料目录的文本节选、清单、数据样例检查及工具试跑结论。八个审查维度都要给出来源；材料预检无阻塞且 Agent 自检通过后才能勾选送审。缺网关、模型调用失败或材料需修订时均不会分派。公开仓库的外部非协作者需要授权才能获得模型自检。

### 材料放在哪里

`proposals/<task-id>/proposal.md` 是提案入口。在 Node 1 内按任务实际需要补齐 instruction.md 或 Word、environment/env_requirements.md、data/、可选 tools/、solution/、tests/、authoring/。可以先开 Draft PR，再在原 PR 内逐次补齐。任务说明、依赖与计算条件、参考方法及预期结果、评分依据都要在送审前具备；任务依赖的数据和工具也须有可核验证据。可以用正文或附件表达，无需为不适用的工具造空目录。Node 2 审核这一整版专家材料，Node 3 据此生成可运行的 Harbor 环境。受限原稿仅交到有权限的来源，供模型阅读的摘录需要获准发往所配网关。每个版本都以整个 Git 目录识别，旧版仅按正文绑定的送审需重新自检和确认。

- 数据预检会在小样例上检查 CSV/TSV、JSON/JSONL、FITS 和 NumPy（本地 NPY/NPZ）文件。报告说明读了哪些列、记录或数组头。完整性、科学标注正确性和全量解题在后续验证。
- 大文件可列入 data/download.md，或提案的“数据集”小节；公开 HTTPS 来源及跳转目标由维护者在 SCI2ENV_DATA_HOSTS 配置。对允许的来源做有限读取和格式探测。私有对象、登录页面或尚未支持的格式，需要接入读取器或补交获授权的可核验样例，不能据链接认定可用。
- 提交了工具时，可在 tools/README.md 的“## 调用示例”下给出 sh 代码块，在“## 预期输出”下给出 text 代码块，平台逐字比较标准输出；也可以随附 tools/smoke.sh 断言结果。工程人员可协助整理已有 CLI/MCP 示例。预检在无网络、受资源限制的临时 Docker 容器中执行，只读挂载 tools 和 data。基础镜像为 python:3.12-slim，维护者可在 SCI2ENV_SMOKE_IMAGE 设置已含科研依赖的镜像。仅有文档或尚无可执行样例时会要求补充。
- 短期 Actions artifact proposal-materials 保存本次预检的清单、有限文本节选与结论；PR 中保留专家可见的反馈和版本记录。模型不会直接取得存储或工具凭据。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | Draft PR 事件自动登记、按材料版本自检、数据抽样、工具冒烟、逐项反馈 | 私有存储适配与自定义工具自动封装 |
| /proposal-review | 提交人勾选确认、自动分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 在同一 PR 对任务包自动运行文件与 TBS 静态检查 | 实现命令、获批版本核验、Agent 写包、镜像构建、oracle/Nop |
| /pr-review | 复用原 PR 转 Ready 与 GitHub 原生人工 review | 评审命令、Agent 评审、盲测/hint 试跑、双审合并门禁与版本登记 |

后两个斜线命令为预留入口。提案批准只记录科学提案的裁决。当前 CI 绿色只表示所列文件与静态检查通过。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。八份原样引入的检查脚本和上游许可证见 [ci_checks](ci_checks)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/task-implementation.toml` | Node 1 已采用科学依据、难度、可解性、结果可验证等维度并补充材料证据；实现 rubric 留给 Node 4 |
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库通过 Draft PR 事件、提交人勾选和评审人评论串联 |
| `.github/reviewer-pool.yml`、`.github/scripts/pick_reviewer.py` | 可参考领域分派，本项目按科学领域自动分派 |
| `validate-task-auto.yml`、`validate-task-report.yml`、`run-trials.yml`、`run-cheat-trials.yml` | 参考只读执行与可信结果回写分离的思路。待确定 Lab 构建、沙箱、模型网关与费用额度后接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

### 校准提案审核 Agent

[回归样例](ci_checks/proposal-cases/cases.json) 使用同一个变星测周期提案，覆盖材料齐全、数据为空、专用工具缺少调用、判分单位冲突。当前标签是合成示范。领域专家可提供经授权的材料预检快照，独立标注总体 pass/revise 及关注维度，再按样例结构加入；标签不会发给模型。

```sh
uv run --locked python -m tools.proposal_eval
uv run --locked python -m tools.proposal_eval --live
```

第一条离线校验样例。第二条需配置与 Actions 相同的模型环境变量，主动调用生产审核器，比对整体和分维度结果，报告漏退与误退。有标签分歧时返回非零；网关失败会报错。日常提案不会触发这组批量调用。这一做法借鉴 TBS 的 `tools/rubric-tuning` 和 `tools/rubric-regression`，评测对象是 Sci2Env 的材料预检报告。

## 本地复现

在 PR 对应的合并结果或已跟进 main 的任务分支运行：

```sh
uv sync --locked
uv run --locked python scripts/check_pr.py origin/main HEAD
```

输入的两个提交分别是比较基线和待检版本，工作区需检出待检版本。材料预检使用独立只读 job、固定提交并隔离试跑；回写 job 仅执行默认分支代码；静态检查使用只读权限，不运行题目提交的 Dockerfile、solution 或 verifier。
