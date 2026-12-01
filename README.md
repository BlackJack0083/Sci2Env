# Sci2Env

用一条 Draft PR 把专家原创的科研提案迭代成可验证的 Harbor 任务。GitHub Actions 负责协作和检查，Python 工具使用 uv 管理。

## 从专家表单到初始 Draft PR

1. 专家在上游表单填写科学问题、输入数据、依赖工具、预期产出和难点，并提供原稿、附件或数据引用。
2. 上游团队负责表单。收到表单提交后，Sci2Env 侧负责自动将原稿和附件整理到 `tasks/<domain>/<field>/<task-name>/`，保留文件名和相对引用，并以填表专家本人授权的 GitHub 身份向默认分支创建 Draft PR。每道题对应一条 PR，PR 作者是该专家。
3. Sci2Env 从 Draft PR 事件开始工作。Node 1 按提交版本读取任务文件，进行材料预检和 Agent 自检，在 PR 中指出需补齐的内容。补充材料推送到同一分支后自动复检。
4. 材料就绪后，系统按目录中的 `<field>` 通知独立评审人。获派者按评论中的版本指令回复 `/approve`、`/revise` 或 `/decline` 并写明理由。
5. 获批后在原任务目录继续实现 Harbor 包。实现阶段加入 `task.toml`、Dockerfile 和可运行的解题及评测脚本，再运行包检查和验收。

表单提交处理程序可调用 `scripts.form_intake` 整理材料并建 PR，随后由 GitHub Actions 接手。上游表单回调、专家登录授权和附件交付需与表单团队联调。

Node 1 实际发送给模型的科学审核标准是 [TBS 的完整原文](rubrics/task-proposal.md)，固定自上游提交 `3a89611`，许可证见 [LICENSE.tbs](ci_checks/LICENSE.tbs)。模型按原模板复述问题、分析七项标准的正反依据，并给出五档结论和理由。[Sci2Env 材料补充](rubrics/proposal-materials.md) 单独规定数据、工具、参考方法与计算条件的证据。科学意见为 Accept、Strong Accept 或 Uncertain 且材料核验通过时自动进入人工评审。Uncertain 表示该科学问题需要领域专家裁决。Reject、Strong Reject 或材料有阻塞时，意见回到原 Draft PR。改 rubric 或模型配置后，在下一次有效的 Draft PR 事件重新检查；已送审的旧配置不能直接批准。配置变更本身不会批量扫描现有 PR。若网关沿用同一模型别名，请维护者同步更新 `SCI2ENV_MODEL_REVISION` 以标识部署版本。

### 表单系统如何交接一次提交

适配器的输入是一次提交专属的目录，含 `form.json` 与 `uploads/`。表单团队可在回调中把实际字段转换为下例结构。文本保留专家原文，上传项指定科研用途；程序据此计算 Git 路径。只有已有答案或附件才写入任务目录。

```json
{
  "domain": "earth-sciences",
  "field": "geosciences",
  "task": "river-cutoff-catalogue",
  "text": {
    "instruction": "根据年度水体图，输出裁弯事件目录 cutoff_events.csv。",
    "environment": "Python 3.12，需读取 NPZ 数组。",
    "solution": "逐年定位新河道形成及旧河弯弃用的时间。",
    "verification": "按事件的一对一时空匹配计算 F1。"
  },
  "attachments": [
    {"role": "data", "upload": "file-01", "name": "index.csv"},
    {"role": "reference", "upload": "file-02", "name": "events.csv"}
  ]
}
```

可选文本字段还有 `downloads`（写入 `data/download.md`）和 `hint`。附件的 role 支持 `instruction`（Markdown/Word 原稿）、`data`、`tool`、`solution`、`expected`、`test`、`reference`、`provenance`、`evidence`。`upload` 相对于该提交的 `uploads/`，`name` 可包含用途目录内的子目录。超过 100 MiB 的单文件使用下载清单。Shell 脚本保留可执行用途，其他 CLI 可指定 `"executable": true`。

```sh
uv run --locked python -m scripts.form_intake form.json --output ./preview
uv run --locked python -m scripts.form_intake form.json --publish BlackJack0083/Sci2Env --expert LOGIN
```

发布命令由表单集成程序运行，`LOGIN` 取自已认证的专家会话。通过环境变量 `SCI2ENV_EXPERT_TOKEN` 注入该专家的 GitHub 用户访问令牌。发布前查询 GitHub 当前用户并核对登录名。此版本在目标仓库创建分支，需要专家具备相应的仓库访问权，用户令牌具有 Contents 和 Pull requests 写权限。令牌仅用于 GitHub 请求。相同初稿重试会复用已有分支和 PR；内容冲突时停止，后续修订提交到现有 PR 分支。

### 维护者配置

在仓库 Actions Variables 中设置 `SCI2ENV_REVIEWERS_BY_FIELD`，例如 `{"astronomy":["alice","bob"],"materials-science":["chen"]}`。这些是配置示例，请替换成真实评审人。可用 `"*"` 声明通用评审组。未设置分领域名单时兼容原变量 `SCI2ENV_REVIEWERS`（空格或逗号分隔）。系统读取 PR 作者的 GitHub 登录名，从评审人选中排除该专家，按 PR 编号在合资格的人选间轮转，返修时优先沿用原评审人。名单为空时在 PR 提示维护者处理。

自检使用维护者指定的兼容 Chat Completions 的网关。配置变量 `SCI2ENV_MODEL_URL`（完整 completions 端点）、`SCI2ENV_MODEL`（模型名），需要认证时设置 Actions Secret `SCI2ENV_MODEL_KEY`。模型读取材料目录的文本节选、清单、数据样例检查及工具试跑结论。各项材料核验须给出文件依据。材料预检无阻塞且 Agent 自检通过后自动送审。缺网关、模型调用失败或材料需修订时均不会分派。公开仓库的外部非协作者需要授权才能获得模型自检。

### 材料放在哪里

以河流裁弯事件目录任务为例，根据表单材料自动创建的初始 PR 可以包含以下材料。文件名为示例，参考方法和评分标准可提交文档或已有脚本。

```text
tasks/earth-sciences/geosciences/river-cutoff-catalogue/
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

题面引用实际输入路径；专家答案和评分参考值保存在相应的参考材料中。受限材料的摘录须获准发往所配模型网关。Node 1 用提交中的材料文件和预检证据识别版本。

- 数据预检会在小样例上检查 CSV/TSV、JSON/JSONL、FITS 和 NumPy（本地 NPY/NPZ）文件。报告说明读了哪些列、记录或数组头。完整性、科学标注正确性和全量解题在后续验证。
- 大文件可列入 data/download.md，或提案的“数据集”小节；公开 HTTPS 来源及跳转目标由维护者在 SCI2ENV_DATA_HOSTS 配置。对允许的来源做有限读取和格式探测。私有对象、登录页面或尚未支持的格式，需要接入读取器或补交获授权的可核验样例，不能据链接认定可用。
- 提交了工具时，可在 tools/README.md 的“## 调用示例”下给出 sh 代码块，在“## 预期输出”下给出 text 代码块，平台逐字比较标准输出；也可以随附 tools/smoke.sh 断言结果。工程人员可协助整理已有 CLI/MCP 示例。预检在无网络、受资源限制的临时 Docker 容器中执行，只读挂载 tools 和 data。基础镜像为 python:3.12-slim，维护者可在 SCI2ENV_SMOKE_IMAGE 设置已含科研依赖的镜像。仅有文档或尚无可执行样例时会要求补充。
- 短期 Actions artifact proposal-materials 保存本次预检的清单、有限文本节选与结论；PR 中保留专家可见的反馈和版本记录。模型不会直接取得存储或工具凭据。

## Node 1 需求：专家材料审查与只读试跑

Node 1 从以专家账号创建的 Draft PR 开始，到某一版科研材料具备人工评审条件为止。专家可先提交已有材料，在同一 PR 内逐次补齐。专家负责原创题面、科学定义、参考方法和验收口径；Review Agent 只读审查本次提交，按需试跑已有工具，并反馈证据与缺口；Node 2 的独立领域评审人负责人工裁决。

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
| /task-proposal | Draft PR 事件自动登记、按材料版本自检、数据抽样、工具冒烟、逐项反馈 | 主动读文件、按需发起只读试跑并回传证据、私有存储适配 |
| /proposal-review | 自检通过后自动分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 在同一 PR 对任务包自动运行文件与 TBS 静态检查 | 实现命令、获批版本核验、Agent 写包、镜像构建、oracle/Nop |
| /pr-review | 复用原 PR 转 Ready 与 GitHub 原生人工 review | 评审命令、Agent 评审、盲测/hint 试跑、双审合并门禁与版本登记 |

后两个斜线命令为预留入口。提案批准只记录科学提案的裁决。当前 CI 绿色只表示所列文件与静态检查通过。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。八份原样引入的检查脚本和上游许可证见 [ci_checks](ci_checks)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/task-implementation.toml` | Node 1 加载完整上游 Markdown 和独立的项目材料补充。实现 rubric 留给 Node 4 |
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库通过 Draft PR 事件、自动分派和评审人评论串联 |
| `.github/reviewer-pool.yml`、`.github/scripts/pick_reviewer.py` | 可参考领域分派，本项目按科学领域自动分派 |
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
uv run --locked python scripts/check_pr.py origin/main HEAD
```

输入的两个提交分别是比较基线和待检版本，工作区需检出待检版本。材料预检使用独立只读 job、固定提交并隔离试跑；回写 job 仅执行默认分支代码；静态检查使用只读权限，不运行题目提交的 Dockerfile、solution 或 verifier。
