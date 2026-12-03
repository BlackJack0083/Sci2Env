# 沙箱模板：带 Docker 的 E2B 沙箱

`node3 --sandbox e2b` 每一轮验证开一个沙箱，在沙箱里的 Docker 中构建镜像、跑参考解和评分，跑完销毁。
这个文件夹用来构建它所需的模板。模板只需构建一次，沙箱服务升级或这里的文件有改动时再建。

## 构建

在能访问沙箱服务的机器上，从仓库根目录运行：

```bash
export E2B_API_KEY=...  E2B_API_URL=...  E2B_DOMAIN=...     # 以及服务自签证书时的 SSL_CERT_FILE
uv run --with 'e2b>=2' python implement/scripts/e2b_template/build_template.py \
    --name node3-docker --base <一个已有的 Debian/Ubuntu 模板> \
    --cpus 4 --memory-mb 8192 [--index https://<站内软件源主机>] [--header Name=value]
```

一次只建一个；失败或超时（`--minutes`，默认 15）会自动删除没建成的模板。

## 模板里有什么

| 文件 | 作用 |
|-|-|
| `start.sh` | 模板的启动命令：把 Docker 的镜像存储挂在内存里（沙箱磁盘很小），启动 Docker 守护进程；给了 `--index` 时再启动软件源中转。模板在它跑起来之后做快照，所以新沙箱一启动 Docker 就已经在运行 |
| `ready.sh` | node3 在每个新沙箱里先跑一次：把沙箱环境里的代理设置交给 Docker 守护进程（拉基础镜像要用），并写进 docker 客户端配置（镜像构建和容器联网要用） |
| `index_relay.py` | 软件源中转。站内软件源的证书只有沙箱认识，镜像里的 pip 不认识；中转在沙箱里按正常方式校验证书，再以明文 HTTP 提供给 `172.17.0.1:3141`（只有本机的容器能访问），路径不变 |

模板里的 Docker 配成默认用 BuildKit（`/etc/docker/daemon.json`），也就是新版 Docker 默认的构建器，同一份 Dockerfile 在这里和在别处含义相同。

## 使用

```bash
export E2B_API_KEY=...  E2B_API_URL=...  E2B_DOMAIN=...
export NODE3_E2B_TEMPLATE=node3-docker        # 默认就是这个名字
export NODE3_E2B_HEADERS=Name=value           # 可选：服务要求的额外请求头
PYTHONPATH=implement/src uv run --locked --with 'e2b>=2' python -m node3 implement <task_dir> \
    --profile sci2env --reviewed-markdown --sandbox e2b \
    --pip-index-url http://172.17.0.1:3141/<软件源路径>/simple --pip-trusted-host 172.17.0.1
```

没有用 `--index` 建模板时，去掉最后一行的两个选项，pip 直接走沙箱的网络。

## 限制

- 镜像放在内存里：两个镜像加容器运行时占用的内存，合计不能超过沙箱内存（建模板时的 `--memory-mb`）。
- 任务包（含数据）先传到沙箱磁盘，要放得下。
- 一轮验证要在沙箱的存活时间内跑完（`NODE3_E2B_TIMEOUT`，默认 3600 秒）。
- Docker 是发行版自带的 `docker.io` 包，版本随基础模板的发行版而定。
- 沙箱里要有 `python3`：node3 用它从容器里取文件，软件源中转也用它。常见的 Debian/Ubuntu 基础模板自带。
