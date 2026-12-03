# 实现模块（Node 3，`/proposal-implement`）

提案获批后，把 `tasks/<domain>/<field>/<task>/` 里的专家材料变成能运行、能自动评分的 Harbor 任务包。在 Docker 里验证通过后，把生成的文件写回同一个文件夹。推送以后走现有的静态检查和 Oracle/Nop 验证。

- 只写自己的文件，**不新增、不修改、不删除任何 `.md`**，所以提案批准不会失效。
- **只有七项检查都在 Docker 里通过（`VERIFIED`）才写回。** 其余情况任务文件夹保持原样，报告里写明要谁改什么。
- 每次运行都留下报告，没有 Docker 时也一样。
- 专家只写了文字、没写成代码的部分（参考解、评分脚本、做错的样例），配置了模型时由模型按专家的文字来写；写出来的文件同样要通过七项检查。见下面“模型”一节。
- 是命令行工具，由 `/proposal-implement` 的工作流调用，也可以由有写权限的人在本机运行。

工作流使用 `node3 implement --reviewed-markdown`。此模式从任务路径、已审 Markdown 和配套任务文件编译，忽略任务根目录的 `task_spec.yaml` 与 `proposal.yaml` 覆盖项。

## 从仓库根目录运行

与提案评审共用仓库根目录的 Python 环境。以下命令同步依赖并对自带的样题做预检，可直接复制运行。

```bash
PYTHONPATH=implement/src uv run --locked python -m node3 precheck \
  implement/examples/tasks/mathematical-and-physical-sciences/mechanics/ringdown-modal-inversion
```

下表用 `node3` 简写 `PYTHONPATH=implement/src uv run --locked python -m node3`。

写回需要 Docker。`--sandbox host` 是在本机试跑（不隔离，只能跑信得过的材料），`--sandbox dry-run` 只列出将要执行的 docker 命令。这两种方式结论最多是 `VERIFIED_PENDING_SANDBOX`，不写回。Docker 可以在本机，也可以在另一台机器上（`--docker-ssh`）或 E2B 沙箱里（`--sandbox e2b`，见“在 E2B 沙箱里验证”），三种情况检查的内容相同，通过都是 `VERIFIED`。

使用 `--docker-ssh` 或 `--sandbox e2b` 时，Docker 所在的机器需要提供 `python3`，用于读取 Docker 返回的单文件数据流。Docker 20.10 和 26.1 都试过。每个声明的求解器产物上限为 1 GiB。评分器收取 `reward.txt`、`reward.json`、`reward-details.json` 和 `ctrf.json`，每个文件上限为 16 MiB。

## 命令

| 命令 | 做什么 |
|---|---|
| `node3 precheck <任务文件夹>` | 格式检查：只读文件，不运行代码，也不联网 |
| `node3 implement <任务文件夹> --sandbox docker` | 生成、验证，通过后写回 |
| `node3 run <任务文件夹>` | 生成、验证，不写回（任务包在 `build/tasks/` 下） |
| `node3 check <任务文件夹>` | 只做静态检查 |
| `node3 gates <任务包>` | 对已有的任务包重新做全部验证 |

`implement` 和 `run` 的结论：

| 结论 | `implement` 退出码 | 写回 | 意思 |
|---|---|---|---|
| `VERIFIED` | 0 | 是 | 七项检查都通过，其中要运行代码的六项都在 Docker 里运行 |
| `VERIFIED_PENDING_SANDBOX` | 3 | 否 | 运行了的检查都通过，但不是在 Docker 里（`host` 或 `dry-run`）。`run` 和 `gates` 这时退出码是 0 |
| `NEEDS_ENGINEER` | 1 | 否 | 要项目组处理，例如没有 Docker、镜像构建失败、模型服务调用失败、模型写的文件没通过检查、文件名冲突 |
| `NEEDS_EXPERT` | 2 | 否 | 要专家补充或改正材料：缺科学判据（没有验收标准、没有解法），或材料互相矛盾 |

`precheck` 通过是 0，不通过是 2。

每次运行都在 `build/runs/<task>/` 留下 `run.json`（给程序读）和 `verification_report.md`（给人读），不会写进任务文件夹。`run.json` 里每张工单的 `question` 已经写全了原因。`build/` 里都是中间文件，不要提交。

## 模型

设了 `SCI2ENV_MODEL` 和 `SCI2ENV_MODEL_URL` 就启用模型，变量名和 `proposal-implement.yml` 传进来的一致：

```bash
export TASK_DIR=implement/examples/tasks/mathematical-and-physical-sciences/mechanics/ringdown-modal-inversion
export SCI2ENV_MODEL=<模型名>
export SCI2ENV_MODEL_URL=https://<网关>/v1          # 基地址，或完整的请求地址
export SCI2ENV_MODEL_KEY=<密钥>                     # 网关允许匿名请求时不用设
export SCI2ENV_MODEL_REVISION=<版本>                # 可选
PYTHONPATH=implement/src uv run --locked python -m node3 implement "$TASK_DIR" \
  --profile sci2env --reviewed-markdown --sandbox docker --out build
```

| 变量 | 说明 |
|---|---|
| `SCI2ENV_MODEL` | 模型名。没有它或没有地址时不用模型 |
| `SCI2ENV_MODEL_URL` | 只写主机名时补 `/v1/chat/completions`；以 `/v1` 结尾时补 `/chat/completions`；其余原样使用，不会重复拼接。以 `/v1/messages` 结尾时按 Anthropic Messages 格式请求，否则按 Chat Completions 格式 |
| `SCI2ENV_MODEL_KEY` | 密钥，可以为空 |
| `SCI2ENV_MODEL_REVISION` | 可选，和模型名一起记在 `run.json` 的 `model` 里 |
| `NODE3_MODEL_MAX_TOKENS` | 可选，一次回答的长度上限，默认 32000；模型服务说超过了它允许的上限时，自动减半再试 |

**模型写什么。** 专家已经有的实现直接用，缺的才写。四种请求各看各的材料：

| 请求 | 什么时候发 | 看得到 | 看不到 | 写出 |
|---|---|---|---|---|
| 环境 | `env_requirements.md` 是一段话，没有 `包名==版本号` | 这段话 | 其余全部 | 要装的包和版本（只能是这段话提到的） |
| 参考解（Track A） | 有 `solution/solution.md`，没有参考解代码 | 题面、解法、做题者能看到的输入文件 | 验收标准、参考值、样例 | `solution/node3_solve.py` |
| 评分脚本（Track B） | 有 `tests/verification.md`，没有评分脚本也没有指标表 | 题面、验收标准、参考值、专家给的样例 | 解法和参考解 | `tests/node3_checks.py` |
| 样例 | 专家没给做错的样例，或评分脚本是模型写的 | 题面、验收标准、参考值 | 参考解、评分脚本 | `tests/examples/node3_*/`、`tests/node3_examples.json` |

**怎么核对模型写的东西。**

- 评分脚本里每个得分项是一个测试，分值照 `verification.md` 写的填（`WEIGHTS`，合计为 1）。reward 是通过的测试的分值之和，全部通过才是 1。专家写的容差、分值和部分分规则不改动。
- 样例和评分脚本是对验收标准的两次独立解读。每份样例都带着“按标准该得多少分”，检查时用评分脚本去判，两边必须一致。
- 参考解必须在 Docker 里得 1 分，不做题必须 0 分，重跑结果一致。解法里写着的结果数字不许抄进程序。
- 哪项没过，就带着原因让写它的那一方重写，最多两轮。给参考解的反馈只有“哪几项没过”和它自己的运行输出，不含评分脚本和参考值。
- 重跑时材料没变，就直接用上次写回的文件，不再请求模型，也不产生改动。

**出了问题找谁。** 缺科学判据或材料互相矛盾是 `NEEDS_EXPERT`。模型服务调不通、回答不能用、重写两轮仍不过、依赖装不上、镜像构建失败，都是 `NEEDS_ENGINEER`，工单里写明原因。模型写的文件有问题，不会算到专家头上。

**密钥。** 只有模型客户端用它：启动时读出并从进程环境里删掉，之后启动的任何进程（包括 docker 命令）都拿不到。它不会写进日志、`run.json`、报告和生成的文件；服务端的报错里带着它时，会先抹掉再记录。`run.json` 记的是模型名、版本、请求次数和请求地址的 SHA-256，不记地址本身。每次请求的输入和回答记在 `build/runs/<task>/model_calls.jsonl`，便于排查。

## 在 E2B 沙箱里验证

机器上没有 Docker 时，可以把验证放进 [E2B](https://e2b.dev) 沙箱：`--sandbox e2b`。每一轮验证开一个沙箱，在沙箱里的 Docker 中做同样的七项检查，做完就销毁，出错或被取消时也一样。`/proposal-implement` 的工作流不用它，仍然用 runner 上的 Docker。

```bash
export E2B_API_KEY=<密钥>                           # 自建的沙箱服务另设 E2B_API_URL、E2B_DOMAIN
PYTHONPATH=implement/src uv run --locked --with 'e2b>=2' python -m node3 implement "$TASK_DIR" \
  --profile sci2env --reviewed-markdown --sandbox e2b --out build
```

| 变量 | 说明 |
|---|---|
| `E2B_API_KEY`、`E2B_API_URL`、`E2B_DOMAIN` | 由 `e2b` 包读取。密钥只留在 node3 自己的进程里，沙箱里的命令和容器拿不到 |
| `NODE3_E2B_TEMPLATE` | 沙箱模板，默认 `node3-docker`。模板里要有 Docker 和 `python3`，构建方法见 [`implement/scripts/e2b_template/`](../implement/scripts/e2b_template/README.md) |
| `NODE3_E2B_TIMEOUT` | 一个沙箱最长存活的秒数，默认 3600。一轮验证要在这段时间内做完 |
| `NODE3_E2B_HEADERS` | 可选，沙箱服务要求的额外请求头，写成 `Name=value,Name=value` |

- `run.json` 的 `sandbox` 仍是 `docker`，另有一项 `docker_host` 说明 Docker 在哪：`local`（本机）、`ssh`（`--docker-ssh`）或 `e2b`。报告的抬头也会写明。
- 拿不到沙箱时（没装 `e2b` 包、密钥不对、模板不存在、名额已满），只做静态检查，结论是 `NEEDS_ENGINEER`，不写回。
- 镜像存在沙箱的内存里，任务包先传到沙箱的磁盘上，两者都要放得下。同时能开几个沙箱由服务的名额决定，node3 一次用一个。
- 这种方式在一套自建的 E2B 服务上验证过（`e2b` 包 2.28.0，沙箱里是 Docker 20.10）；公有的 e2b.dev 没有试过。

## 流程

| 步骤 | 输入 | 输出 |
|---|---|---|
| 1. 读材料 | 任务文件夹 | 一份结构化的任务说明，和缺什么、哪里说不清的清单 |
| 2. 建环境 | 任务说明、数据、工具 | `task.toml`、两个 Dockerfile |
| 3. 生成评分文件和参考解入口 | 验收标准、标准答案；参考解（两边互相看不到） | `tests/` 里的评分文件、`solution/solve.sh`；缺的代码由模型写 |
| 4. 验证 | 任务包 | 七项检查的结果：静态检查、正反例、镜像构建、参考解必须 1 分、不做题必须 0 分、重跑结果一致、评分文件格式。模型写的文件没过时，带原因重写再验证 |
| 5. 写回（只在 `VERIFIED` 时） | 通过验证的任务包 | 改动的文件列表 |
| 6. 报告 | 以上全部 | 中文报告 |

## 怎么评分

按顺序选第一个有的：

1. 专家的 `tests/test.sh`：原样使用，由它写出 reward。
2. 专家的 `tests/test_*.py`：全部通过 1 分，否则 0 分。
3. `tests/verification.md` 里的“验收指标”表：逐项比误差。全部达标 1 分，否则给部分分（最高 0.9）。
4. 只有文字说明：由模型写 `tests/node3_checks.py`，按专家写的分值给部分分。没有配置模型时停下，由项目组补写 `tests/test_outputs.py`（不是 Markdown，批准不失效）。

不做题必须恰好 0 分，参考解必须恰好 1 分。评分在单独的、断网的容器里进行。

## 写回的文件

- Harbor 规定的五个名字：`task.toml`、`environment/Dockerfile`、`tests/Dockerfile`、`tests/test.sh`、`solution/solve.sh`。专家已经有的，用专家的，不覆盖。
- 其余文件都以 `node3_` 开头，不会和专家的文件重名。模型写的是 `solution/node3_solve.py`、`tests/node3_checks.py`、`tests/node3_examples.json` 和 `tests/examples/node3_*/`。
- `environment/data/`、`environment/tools/`：`data/`、`tools/` 的副本，因为 Harbor 只用 `environment/` 构建做题镜像。`.md` 文件和名字以 `.git` 开头的文件（如 `.gitkeep`）不复制。文件太多时改成一个 tar（例如 `environment/node3_data.tar`），Dockerfile 用 `ADD` 解开，做题者看到的不变。原因：`same_materials()` 用的 GitHub 比较接口最多列 300 个文件，改动达到 300 个，批准就会失效。

材料没变时重跑，不会产生任何改动。

两处默认做法：

- 题面只写了交付文件的名字（如“交付 result.json”）、没写放在哪时，按做题目录收取，也就是 `/root/result.json`。
- 学科和方向以任务路径为准。路径里的名字不在 node3 的学科表里时只提示，不拦截。

## 还没做的

- 评分只支持脚本，不支持让模型当评委打分。
- 不会自己推送：写回以后由工作流或人提交。
- `data/download.md` 里的大文件不会自动下载。
- 电脑配置和时限一律用默认值（1 核、2 GB 内存、8 小时），不读专家写的要求。

## 示例和测试

`implement/examples/tasks/` 有两道示例题，题目和作者都是虚构的，只用来测试。

```bash
uv run --locked --with pytest --with numpy --with scipy python -m pytest implement/tests -q
```

## 许可证和来源

实现模块（`implement/src/node3/`）以 Apache License 2.0 发布。

node3 里有一部分代码来自 Terminal-Bench-Science（下面简称 TB-Science）。

- 上游仓库：<https://github.com/harbor-framework/terminal-bench-science>
- 上游版本：commit `3a8961189e61996815243931bccbdfe044951c1c`
- 许可证：Apache License 2.0，全文见 [LICENSE.tbs](../LICENSE.tbs)（原样复制，没有改动）
- 版权：Copyright 2026 Harbor Framework Team
- 上游没有 NOTICE 文件

### 直接复制的文件

| node3 的文件 | 上游文件 | 改了什么 |
|---|---|---|
| `implement/src/node3/gates/static_check/tb_binary_reward.py` | `ci_checks/check-binary-reward.py` | 删掉模块说明和命令行入口，改由 node3 的 `binary-reward` 规则调用；判断逻辑没改 |

### 照着上游改写的部分

上游的检查是 Bash 脚本或带命令行的 Python 脚本。node3 用 Python 重写了其中一部分，判断标准照上游。

| node3 的文件 | 哪一部分 | 上游文件 |
|---|---|---|
| `implement/src/node3/gates/static_check/rules.py` | `trial-network-fetch` | `ci_checks/check-trial-network-fetch.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `pip-pinning` | `ci_checks/check-pip-pinning.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `task-absolute-path` | `ci_checks/check-task-absolute-path.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `compose-host-binds` | `ci_checks/check-compose-host-binds.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `test-file-references` | `ci_checks/check-test-file-references.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `separate-verifier` 里的匹配式 | `ci_checks/check-separate-verifier.sh` |
| `implement/src/node3/gates/static_check/rules.py` | `task-readme` 的字数统计 | `ci_checks/check-task-readme.sh` |
| `implement/src/node3/pipeline/readme.py` | `managed_header` | `tools/task-readme/generate.py` |
