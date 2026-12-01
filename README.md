# Sci2Env

用一条 Draft PR 把专家原创的科研提案迭代成可验证的 Harbor 任务。GitHub Actions 负责协作和检查，Python 工具使用 uv 管理。

## 提交第一道题

1. 从 main 建分支，复制 [提案模板](templates/proposal.md) 到 `proposals/<task-id>/proposal.md`。任务 ID 使用小写英文、数字和连字符。将专家原稿提交为第一个 commit，打开 **Draft PR**。大数据和专家 Solution 使用受控、带版本的材料引用。
2. 在 PR 描述的“科学领域”填入研究方向。开 Draft PR 后，Action 自动登记专家原稿。原稿变更会产生新记录；只改实现文件会沿用该版提案反馈。配置模型网关后，Agent 在 PR 留下自检问题，专家自行修订原稿。
3. 阅读当前版本的反馈后，PR 提交人在描述里勾选 **确认送审**。系统固定该版提案，按科学领域从独立评审人名单中自动选人，并在 PR 通知对方。提交人无需输入节点名或选择评审账号。已有 PR 可在描述中加一行 `- [ ] 确认送审`。
4. 获派评审人在评论首行写 `/approve <送审 SHA>`、`/revise <送审 SHA>` 或 `/decline <送审 SHA>`，下一行写理由。返修后在原 PR 看新反馈，取消勾选再勾选即可重新送审。提案内容变化会使旧版送审决定无法用于新稿。
5. 获批后在同一分支的 `tasks/<task-id>/` 开发。任务包变动会触发三项上游静态检查。专家确认后将原 PR 转 Ready，由维护者组织最终验收。

### 维护者配置

在仓库 Actions Variables 中设置 `SCI2ENV_REVIEWERS_BY_FIELD`，例如 `{"天文":["alice","bob"],"材料":["chen"]}`。这些是配置示例，请替换成真实评审人。可用 `"*"` 声明通用评审组。未设置分领域名单时兼容原变量 `SCI2ENV_REVIEWERS`（空格或逗号分隔）。系统排除 PR 提交人，按 PR 编号在合资格的人选间轮转，返修时优先沿用原评审人。名单为空时在 PR 提示维护者处理。

自检使用维护者指定的兼容 Chat Completions 的网关。配置变量 `SCI2ENV_MODEL_URL`（完整 completions 端点）、`SCI2ENV_MODEL`（模型名），需要认证时设置 Actions Secret `SCI2ENV_MODEL_KEY`。提交给模型的材料仅为提案正文。未配置网关时 PR 明示本次只有基础文件检查，仍支持人工审核。已配置的网关调用失败会产生失败记录，重试成功前不会分派。公开仓库的外部非协作者仅走基础检查；私有仓库和公开仓库的成员、所有者、协作者可自动调用模型。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | Draft PR 事件自动登记、按提案版本触发自检、配置网关后 Agent 辅助提问 | 工具封装与沙箱验证 |
| /proposal-review | 提交人勾选确认、自动分派、人工裁决、意见与送审版本关联、同 PR 返修 | 真实评审名单及现场联调 |
| /proposal-implement | 在同一 PR 对任务包自动运行文件与 TBS 静态检查 | 实现命令、获批版本核验、Agent 写包、镜像构建、oracle/Nop |
| /pr-review | 复用原 PR 转 Ready 与 GitHub 原生人工 review | 评审命令、Agent 评审、盲测/hint 试跑、双审合并门禁与版本登记 |

后两个斜线命令为预留入口。提案批准只记录科学提案的裁决。当前 CI 绿色只表示所列文件与静态检查通过。

## 借鉴 Terminal-Bench-Science

上游基线为 [3a89611](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c)。三份原样引入的检查脚本和上游许可证见 [third_party/tbs](third_party/tbs)。项目启用独立 verifier 镜像，此要求在任务实现阶段检查。

| 上游文件 | Sci2Env 的处理 |
| --- | --- |
| `ci_checks/check-separate-verifier.sh` | 原样使用，检查单独的 verifier 配置、镜像和产物路径 |
| `ci_checks/check-dockerfile-platform.sh`、`check-nproc.sh` | 原样使用，检查硬编码的基础镜像架构和任务脚本中无约束的 nproc |
| `rubrics/task-proposal.md`、`rubrics/task-implementation.toml` | 参考可验证性、说明与判分一致性等维度。后续按 Sci2Env 的训练目标筛选，区分专家自检与人工裁决 |
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库通过 Draft PR 事件、提交人勾选和评审人评论串联 |
| `.github/reviewer-pool.yml`、`.github/scripts/pick_reviewer.py` | 可参考领域分派，本项目按科学领域自动分派 |
| `validate-task-auto.yml`、`validate-task-report.yml`、`run-trials.yml`、`run-cheat-trials.yml` | 参考只读执行与可信结果回写分离的思路。待确定 Lab 构建、沙箱、模型网关与费用额度后接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

## 本地复现

在 PR 对应的合并结果或已跟进 main 的任务分支运行：

```sh
uv sync --locked
uv run --locked python scripts/check_pr.py origin/main HEAD
```

输入的两个提交分别是比较基线和待检版本，工作区需检出待检版本。提案工作流只执行默认分支脚本，按提交号通过 GitHub API 读取原稿；静态检查使用只读权限，不运行题目提交的 Dockerfile、solution 或 verifier。
