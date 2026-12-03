# 第三方代码说明（Third-party notices）

node3 里有一部分代码来自 Terminal-Bench-Science（下面简称 TB-Science）。

- 上游仓库：<https://github.com/harbor-framework/terminal-bench-science>
- 上游版本：commit `3a8961189e61996815243931bccbdfe044951c1c`
- 许可证：Apache License 2.0，全文见 [LICENSE.tbs](LICENSE.tbs)（原样复制，没有改动）
- 版权：Copyright 2026 Harbor Framework Team
- 上游没有 NOTICE 文件

## 直接复制的文件

| node3 的文件 | 上游文件 | 改了什么 |
|---|---|---|
| `src/node3/gates/static_check/tb_binary_reward.py` | `ci_checks/check-binary-reward.py` | 删掉模块说明和命令行入口，改由 node3 的 `binary-reward` 规则调用；判断逻辑没改 |

## 照着上游改写的部分

上游的检查是 Bash 脚本或带命令行的 Python 脚本。node3 用 Python 重写了其中一部分，判断标准照上游。

| node3 的文件 | 哪一部分 | 上游文件 |
|---|---|---|
| `src/node3/gates/static_check/rules.py` | `trial-network-fetch` | `ci_checks/check-trial-network-fetch.sh` |
| `src/node3/gates/static_check/rules.py` | `pip-pinning` | `ci_checks/check-pip-pinning.sh` |
| `src/node3/gates/static_check/rules.py` | `task-absolute-path` | `ci_checks/check-task-absolute-path.sh` |
| `src/node3/gates/static_check/rules.py` | `compose-host-binds` | `ci_checks/check-compose-host-binds.sh` |
| `src/node3/gates/static_check/rules.py` | `test-file-references` | `ci_checks/check-test-file-references.sh` |
| `src/node3/gates/static_check/rules.py` | `separate-verifier` 里的匹配式 | `ci_checks/check-separate-verifier.sh` |
| `src/node3/gates/static_check/rules.py` | `task-readme` 的字数统计 | `ci_checks/check-task-readme.sh` |
| `src/node3/pipeline/readme.py` | `managed_header` | `tools/task-readme/generate.py` |

其余代码是 node3 自己写的，同样以 Apache License 2.0 发布，全文见 [LICENSE](LICENSE)。
