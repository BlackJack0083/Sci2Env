# 实现模块（Node 3，`/proposal-implement`）

提案获批后，把 `tasks/<domain>/<field>/<task>/` 里的专家材料变成能运行、能自动评分的 Harbor 任务包。验证通过后，把生成的文件写回同一个文件夹。推送以后走现有的静态检查和 Oracle/Nop 验证。

- 只写自己的文件，**不新增、不修改、不删除任何 `.md`**，所以提案批准不会失效。
- 没通过就不写回，报告里写明要谁改什么。
- 现在是命令行工具：由有写权限的人运行，再推送。还没有接进 GitHub Actions，也没有用大模型。

## 安装

```bash
pip install ./implement          # 需要 Python 3.10 或更新
```

正式验证需要 Docker。没有 Docker 时在本机试跑（不隔离，只能跑信得过的材料），结论最多是 `VERIFIED_PENDING_SANDBOX`。

## 命令

| 命令 | 做什么 |
|---|---|
| `node3 precheck <任务文件夹>` | 格式检查：只读文件，不运行代码，也不联网 |
| `node3 implement <任务文件夹>` | 生成、验证、写回 |
| `node3 run <任务文件夹>` | 生成、验证，不写回 |
| `node3 check <任务文件夹>` | 只做静态检查 |
| `node3 gates <任务包>` | 对已有的任务包重新做全部验证 |

`implement` 和 `run` 的结论：

| 结论 | 退出码 | 意思 |
|---|---|---|
| `VERIFIED` | 0 | 在 Docker 里全部通过 |
| `VERIFIED_PENDING_SANDBOX` | 0 | 本机试跑通过，还没有在 Docker 里跑。也会写回 |
| `NEEDS_ENGINEER` | 1 | 要项目组处理，例如缺评分脚本、文件名冲突 |
| `NEEDS_EXPERT` | 2 | 要专家补充或改正材料 |

`precheck` 通过是 0，不通过是 2。报告在 `build/runs/<task>/verification_report.md`，不会写进任务文件夹。`build/` 里都是中间文件，不要提交。

## 流程

| 步骤 | 输入 | 输出 |
|---|---|---|
| 1. 读材料 | 任务文件夹 | 一份结构化的任务说明，和缺什么、哪里说不清的清单 |
| 2. 建环境 | 任务说明、数据、工具 | `task.toml`、两个 Dockerfile |
| 3. 生成评分文件和参考解入口 | 验收标准、标准答案；参考解（两边互相看不到） | `tests/` 里的评分文件、`solution/solve.sh` |
| 4. 验证 | 任务包 | 七项检查的结果：静态检查、正反例、镜像构建、参考解必须 1 分、不做题必须 0 分、重跑结果一致、评分文件格式 |
| 5. 写回 | 通过验证的任务包 | 改动的文件列表 |
| 6. 报告 | 以上全部 | 中文报告 |

## 怎么评分

按顺序选第一个有的：

1. 专家的 `tests/test.sh`：原样使用，由它写出 reward。
2. 专家的 `tests/test_*.py`：全部通过 1 分，否则 0 分。
3. `tests/verification.md` 里的“验收指标”表：逐项比误差。全部达标 1 分，否则给部分分（最高 0.9）。
4. 只有文字说明：停下，由项目组补写 `tests/test_outputs.py`（不是 Markdown，批准不失效）。

不做题必须恰好 0 分，参考解必须恰好 1 分。评分在单独的、断网的容器里进行。

## 写回的文件

- Harbor 规定的五个名字：`task.toml`、`environment/Dockerfile`、`tests/Dockerfile`、`tests/test.sh`、`solution/solve.sh`。专家已经有的，用专家的，不覆盖。
- 其余文件都以 `node3_` 开头，不会和专家的文件重名。
- `environment/data/`、`environment/tools/`：`data/`、`tools/` 的副本，因为 Harbor 只用 `environment/` 构建做题镜像。文件太多时改成一个 tar（例如 `environment/node3_data.tar`），Dockerfile 用 `ADD` 解开，做题者看到的不变。原因：`same_materials()` 用的 GitHub 比较接口最多列 300 个文件，改动达到 300 个，批准就会失效。

材料没变时重跑，不会产生任何改动。

## 还没做的

- 没有接进 GitHub Actions，也不会自动推送。
- 没有接大模型：评分脚本和只有文字的参考解，要由人补写。
- `data/download.md` 里的大文件不会自动下载。
- 电脑配置和时限一律用默认值（1 核、2 GB 内存、8 小时），不读专家写的要求。

## 示例和测试

`examples/tasks/` 有两道示例题，题目和作者都是虚构的，只用来测试。

```bash
pip install "./implement[dev,example]"
cd implement && python3 -m pytest tests -q
```

## 来源

部分静态规则改写自 [Terminal-Bench-Science](https://github.com/harbor-framework/terminal-bench-science)（Apache-2.0），清单见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，许可证全文见 [LICENSE.tbs](LICENSE.tbs)。
