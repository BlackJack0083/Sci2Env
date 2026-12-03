# GitLab MR 的 H 沙盒评审

工作流使用项目现有的内网 Runner。一次 MR 评论触发短时的提交作业，另一个定时作业收取结果。Harbor 在 H 的 CPU Sysbox 中运行。Runner 应能访问 GitLab API、H 和内网 S3，并提供 Git、Python 和 uv；uv 可使用内网索引或预热的依赖缓存。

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
