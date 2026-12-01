# Harbor 任务包静态检查

八个 shell 脚本均逐字取自 [Terminal-Bench-Science 的 ci_checks](https://github.com/harbor-framework/terminal-bench-science/tree/3a8961189e61996815243931bccbdfe044951c1c/ci_checks)，许可证见 [LICENSE.tbs](LICENSE.tbs)。由 [PR 工作流](../.github/workflows/check-pr.yml) 直接调用，参数是本次变更的任务目录。

| 检查 | 检查范围 |
|---|---|
| check-separate-verifier | 独立判分配置、verifier 镜像和产物目录 |
| check-dockerfile-platform、check-nproc | 显式固定镜像架构、无约束并行 |
| check-dockerfile-references | 解题 Dockerfile 中引用参考解或测试脚本的常见路径 |
| check-compose-host-binds | 环境 Compose 的宿主机目录挂载 |
| check-verifier-tooling-baked、check-trial-network-fetch | 判分脚本临时安装测试工具、运行期访问外部网络的常见写法 |
| check-pip-pinning | Dockerfile、test.sh 和 solve.sh 中的 pip 安装版本约束 |

TBS 的其余脚本分属其他阶段或不同规则。例如 check-task-proposal-link 依赖 Discussion，check-task-fields 依赖上游发布元数据，check-task-timeout 固定 8 小时，check-binary-reward 要求二元分数。check-verifier-output 需要一次实际 Harbor 运行的产物，属于执行检查。提案科学性审查使用独立的 rubric，见 [随仓库提供的原文](../rubrics/task-proposal.md) 与 [上游 rubric](https://github.com/harbor-framework/terminal-bench-science/blob/3a8961189e61996815243931bccbdfe044951c1c/rubrics/task-proposal.md)。
