# GitLab MR 的 H 沙盒评审

工作流使用项目现有的内网 Runner。一次 MR 评论触发短时的提交作业，另一个定时作业收取结果。Harbor 在 H 的 CPU Sysbox 中运行。Runner 应能访问 GitLab API、H 和内网 S3，并提供 Git、Python 和 uv；uv 可使用内网索引或预热的依赖缓存。

## 分支和任务目录

| 用途 | 分支 | 任务材料的位置 |
|---|---|---|
| GitHub Actions | `main` | 同一仓库中的 `tasks/<domain>/<field>/<task>/` |
| 内网 GitLab 迁移 | `feature/gitlab-h-sandbox-review` | 一题一仓的目标布局为 `scienv/<domain>/<field>/<task>` 项目的根目录 |

新 GitLab 任务仓库直接提交 `instruction.md`、`environment/`、`solution/`、`tests/` 以及任务所需的 `data/`、`tools/` 等文件。仓库根目录就是这道题的任务包目录。例如，验证脚本在两个平台的任务包内都叫 `tests/test.sh`。GitLab 的二级群组提供学科信息。

当前 GitLab 工作流仍在同一项目中按原 `tasks/<domain>/<field>/<task>/` 读取和写回。下面的配置用于这种联调布局。一题一仓还需要接入任务项目的 MR、将仓库根目录映射为 CLI 输入，并按相对路径写回该 MR。

任务生成（`implement/`）、评审标准（`rubrics/`）和静态检查（`ci_checks/`）沿用同一份代码。通用规则在 `main` 维护并同步到迁移分支；GitLab 事件、权限、Runner、MR 回写和任务定位在迁移分支适配。

## 接入测试项目

1. 将本分支推到测试项目，保护用作控制端的分支。默认使用项目的受保护默认分支；单独联调时，将项目变量 `SCI2ENV_GITLAB_REVIEW_REF` 设为受保护的测试分支名，样题 MR 也以该分支为目标。受信任的 CI、rubric 和 worker 从控制分支读取。MR head 只用于打包任务目录。
2. 给现有内网 Runner 添加 `scienv-internal` tag，或把 `.gitlab-ci.yml` 的 tag 改为其已有的标签。在项目的受保护 CI 变量中配置 [H 和对象存储运行参数](README.md)，包括 `SCI2ENV_SANDBOX_IMAGE` 的完整镜像摘要。保留 `SCI2ENV_TRIAL_STORE` 的项目根前缀；GitLab 自动使用其下的 `gitlab/<项目 ID>/reviews/`。密钥使用 masked 变量。
3. 配置项目访问令牌 `SCI2ENV_GITLAB_TOKEN`（api scope），对应 bot 需要能读 MR、项目成员和评论，以及创建、修改它自己的 MR 评论。评审人沿用 GitHub 的写权限门槛，在 GitLab 对应 Developer 及以上。
4. 在项目创建 pipeline trigger token，并添加项目 webhook，仅勾选 **Comments / Note events**。URL 使用 GitLab 的 pipeline trigger 端点，ref 填受保护的控制分支，分支名中的斜杠须 URL 编码。若实例限制向自身内网地址投递 webhook，需使用 Lab 已允许的接入地址。

   ```text
   https://<gitlab>/api/v4/projects/<project-id>/ref/<encoded-ref>/trigger/pipeline?token=<trigger-token>
   ```

   GitLab 将事件写入文件变量 `TRIGGER_PAYLOAD`。普通评论、机器人反馈、编辑评论和 issue 评论会被跳过。命令作者取自 GitLab 重新读取的原始 MR note，再核对实际项目权限。
5. 给同一控制分支添加 Pipeline Schedule，例如每五分钟一次，实际频率以实例设置为准。两个 job 使用同一 `resource_group`，提交和结果回写可在不同 runner 上先后执行。每个未完成请求只占一个 S3 待收条目。

## 提案批准记录

本分支接入任务包评审，读取既有的提案裁决记录格式。GitLab 的提案阶段应在实际人工裁决后，以受信任 bot 身份向同一 MR 发布记录。若发布裁决和发布任务包评审的 bot 不同，用 `SCI2ENV_PROPOSAL_BOT_ID` 指定裁决 bot 的数值用户 ID。以下是批准记录的首行格式。

```text
<!-- sci2env-proposal {"state":"approved","head":"<已批准的40位提交SHA>","path":"tasks/<domain>/<field>/<task>","image_paths":[]} -->
```

`image_paths` 应包含本轮评审读取的仓库内图片路径。新的登记、送审、返修或拒绝记录可使旧批准失效。修改过提案 Markdown 或引用图片的提交需要重新提案评审。只有标签或普通用户粘贴的记录不足以启动评审。若 GitLab 的提案工作流尚未迁移，联调时仅由指定 bot 将已有、可核实的人工裁决登记到测试 MR。

## 验收

向已有批准记录和完整任务包的 MR 新发一条 `/review`。确认 submit 作业退出后沙盒仍在运行。collect 作业应更新 bot 的同一条占位评论，显示受检 SHA、运行编号和各项反馈。重复投递同一 note ID 应复用原运行。过期提交的结果归档并标记为过期；失败和 rubric 未通过分别显示。

[GitLab pipeline triggers](https://docs.gitlab.com/ci/triggers/) · [评论事件](https://docs.gitlab.com/user/project/integrations/webhook_events/#comment-events) · [Pipeline schedules](https://docs.gitlab.com/ci/pipelines/schedules/)

## 提案实现与写回

在同一项目中沿用 `tasks/<domain>/<field>/<task>/`。上述 webhook 和 schedule 同时驱动
`proposal-implement` 和 `collect-implementations`。收到**新发布**的已批准裁决 bot 评论时自动提交。
已批准的 MR 也可以由 Developer 及以上成员评论 `/proposal-implement` 重试。
单独贴标签或发表尚未裁决的批准命令都不会启动实现。提案裁决记录由提案评审端生成。

- Runner 从批准记录锁定任务目录、MR 的 SHA 和来源分支，从受保护的 CI 提交读取 #4 的 CLI。
  H Sysbox 在临时副本执行 `node3 implement --profile sci2env --reviewed-markdown --sandbox docker`。
  H 输入和结果放在已有 S3 根前缀下的 `gitlab/<project-id>/implementations/<mr-iid>/<note-id>/`。
  收取结果沿用前面的定时作业配置，各 phase 沙盒租期为 90 分钟。
- 模型沿用 #4 的 `SCI2ENV_MODEL`（例如 `ecnu-max`）、`SCI2ENV_MODEL_URL`、`SCI2ENV_MODEL_KEY` 和可选的 `SCI2ENV_MODEL_REVISION`。
  如任务镜像的构建依赖内网 PyPI，可以传入 #4 已支持的 `NODE3_PIP_INDEX_URL` 和 `NODE3_PIP_TRUSTED_HOST`。
  使用前述已固化的 Harbor 镜像；其 Python 环境已经包含 node3 的运行依赖。
  相似度检查也用该索引安装 scikit-learn==1.6.1。写回后按原 Harbor 流程从已提交的 Dockerfile 重建；该构建需要能访问 Dockerfile 使用的依赖源。node3 的构建参数不会自动成为 Harbor 的构建参数。
- `SCI2ENV_GITLAB_TOKEN` 对应的 bot 还需要有向本项目未保护 MR 来源分支推送的权限（例如项目 Developer，token 的 api scope）。
  生成沙盒仅收到模型配置和限时的 S3 对象 URL。写回前 Runner 重新核对批准、版本、七项门禁、文件所有权和实际 Git 差异。
- 写回后，下一轮定时回收见到新的 MR head 时，单独对该提交运行静态检查、相似度检查、镜像构建和 Harbor Oracle/NOP。
  当前 H 使用 CPU，其他计算后端报告需处理。实现失败时原 MR 评论列出 CLI 返回的专家或工程待办。
  `/review` 继续单独触发。此流程不自动合并 MR。
