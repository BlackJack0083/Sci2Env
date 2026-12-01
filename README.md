# Sci2Env

用一条 Draft PR 把专家原创的科研提案迭代成可验证的 Harbor 任务。GitHub Actions 负责协作和检查，Python 工具使用 uv 管理。

## 提交第一道题

1. 从 main 建分支，复制 [提案模板](templates/proposal.md) 到 `proposals/<task-id>/proposal.md`。任务 ID 使用小写英文、数字和连字符。将专家原稿提交为第一个 commit，打开 **Draft PR**。大数据和专家 Solution 使用受控、带版本的材料引用。
2. 提交人可评论 `/task-proposal` 查询原稿路径与提交号。首版仅做版本登记和文件检查；文字质量由专家和评审人判断。
3. 提交人评论 `/proposal-review @login` 送审。仓库维护者须先在 Settings → Secrets and variables → Actions → Variables 创建 `SCI2ENV_REVIEWERS`，值为领域评审人的 GitHub 登录名，以空格或逗号分隔。评审人需要能在此 PR 评论。提交人不可自审。
4. 获派评审人在评论首行写 `/approve <完整 SHA>`、`/revise <完整 SHA>` 或 `/decline <完整 SHA>`，下一行写理由。Action 在 PR 记录版本、裁决和意见来源。返修后在原 PR 重新送审。拒绝记录本轮裁决，关闭 PR 由维护者决定。
5. 获批后在同一分支的 `tasks/<task-id>/` 开发。任务包变动会触发三项上游静态检查。专家确认后将原 PR 转 Ready，由维护者组织最终验收。

## 四个业务节点与当前实现

| 节点 | 已接入 | 待接入 |
| --- | --- | --- |
| /task-proposal | Draft PR、专家原稿版本识别和路径检查 | Agent 辅助提问、工具封装与沙箱验证 |
| /proposal-review | 受控领域评审名单、人工裁决、意见与 commit 关联、同 PR 返修 | 按学科自动推荐评审人 |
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
| `proposal-review.yml`、`approve-proposal.yml`、`decline-proposal.yml` | 保留人工决定、回写记录的做法。上游监听 Discussion，本仓库重写为 PR 评论入口 |
| `.github/reviewer-pool.yml`、`.github/scripts/pick_reviewer.py` | 可参考领域分派，初期用本项目评审名单指定人选 |
| `validate-task-auto.yml`、`validate-task-report.yml`、`run-trials.yml`、`run-cheat-trials.yml` | 参考只读执行与可信结果回写分离的思路。待确定 Lab 构建、沙箱、模型网关与费用额度后接入 |
| `check-binary-reward.sh` | 保留科研任务定义连续或分项 reward 的空间，暂不启用二元得分限制 |

## 本地复现

在 PR 对应的合并结果或已跟进 main 的任务分支运行：

```sh
uv sync --locked
uv run --locked python scripts/check_pr.py origin/main HEAD
```

输入的两个提交分别是比较基线和待检版本，工作区需检出待检版本。评论工作流只从默认分支运行脚本；静态检查使用只读权限，不运行题目提交的 Dockerfile、solution 或 verifier。
