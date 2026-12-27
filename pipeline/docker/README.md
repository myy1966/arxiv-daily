# 每日更新的容器

定时检测 arXiv 新列表，运行 `pipeline/daily.py`，提交并推送。本目录只提供镜像；在哪里运行、密钥怎么放、告警发到哪里，由部署它的项目决定。

镜像里只有 `scheduler.py` 和它要用的 git、ssh。流水线代码来自 `/data/repo` 里的克隆，每次检测前自动更新，所以改流水线不用重建镜像，只有改了本目录才要重建。

```bash
docker build -t arxiv-daily:<版本> pipeline/docker
```

## 1. 部署约定

```yaml
services:
  arxiv-daily:
    image: arxiv-daily:<版本>
    container_name: arxiv-daily
    environment:
      - PUID=1000
      - PGID=1000
      - ARXIV_UPDATE_API=https://api.deepseek.com
      - ARXIV_UPDATE_MODEL=deepseek-flash
      - ARXIV_UPDATE_KEY_FILE=/run/secrets/llm_key
      - GIT_USER_NAME=<提交者名字>
      - GIT_USER_EMAIL=<提交者邮箱>
      - AUTO_PUSH=true
    volumes:
      - <数据目录>:/data
      - <密钥目录>/llm_key:/run/secrets/llm_key:ro
      - <密钥目录>/deploy_key:/run/secrets/deploy_key:ro
    restart: unless-stopped
```

不开端口，只需要能访问 arXiv、LLM API 和 GitHub。

| 环境变量 | 必填 | 说明 |
|---|---|---|
| `PUID`、`PGID` | 否 | 运行用户，默认 1000 |
| `ARXIV_UPDATE_API`、`ARXIV_UPDATE_MODEL` | 是 | LLM 的地址和模型名 |
| `ARXIV_UPDATE_KEY_FILE` | 二选一 | 存放 LLM 密钥的文件，推荐 |
| `ARXIV_UPDATE_KEY` | 二选一 | 直接给密钥，`docker inspect` 能看到 |
| `ARXIV_UPDATE_CONTACT` | 否 | 写进访问 arXiv 的 User-Agent |
| `GIT_USER_NAME`、`GIT_USER_EMAIL` | 是 | 提交者，会公开在提交记录里 |
| `AUTO_PUSH` | 否 | `true` 时校验通过就推送，网站随即更新；默认 `false`，只提交 |
| `GIT_REMOTE` | 否 | 默认是本仓库的 SSH 地址 |
| `GIT_SSH_COMMAND` | 否 | 替换默认的 ssh 命令，用于代理 |

- **deploy key**：在 GitHub 仓库的 Settings → Deploy keys 添加，勾选写权限。它只对这一个仓库有效。
- **密钥文件**：两个文件都属于 `PUID`，权限 600，否则 ssh 拒绝使用。

`/data` 的内容：

| 路径 | 内容 | 备份 |
|---|---|---|
| `repo/` | 仓库的浅克隆，由程序管理，不要手动修改 | 不用 |
| `cache/pages/` | 列表页存档，`--date`、`--patch` 和 tag 复查要用 | 要 |
| `cache/abstract_index.json` | 摘要复用索引，丢了会从 `pages/` 重建 | 不用 |
| `cache/debug/` | LLM 原始输出，保留 60 天 | 不用 |
| `status.json` | 状态，见第 3 节 | 不用 |

### 代理

- arXiv 和 LLM API：设 `HTTPS_PROXY=http://<主机>:<端口>`，不走代理的域名写进 `NO_PROXY`。只支持 HTTP 代理，不支持 SOCKS。
- GitHub：ssh 不读上面的变量，要用 `GIT_SSH_COMMAND`。SOCKS5 的写法：

  ```
  ssh -i /run/secrets/deploy_key -o IdentitiesOnly=yes -o BatchMode=yes -o ProxyCommand='nc -X 5 -x <主机>:<端口> %h %p'
  ```

### 首次部署

1. 把原来机器上 `~/.cache/arxiv-update/` 里的 `pages/` 和 `abstract_index.json` 复制到 `/data/cache/`，属主改成 `PUID:PGID`。不复制也能运行，但旧论文的摘要不能复用。
2. 启动。容器会立刻克隆仓库；`AUTO_PUSH=true` 时还会试推一次（不会真的推送），确认 deploy key 有写权限。
3. `docker exec arxiv-daily arxiv-daily status` 应显示 `"state": "ok"`。

之后在别的机器上改仓库，动手前先拉取。

## 2. 检测

周一至周五 12:05–13:20 和 18:05–23:50，每 15 分钟一次，时区是 `scheduler.py` 的 `TZ_NAME`，与容器的 `TZ` 无关。这些时间都避开了 LLM API 的高峰时段。

每次检测：

1. 更新克隆。
2. 当天两个分类的文章都已提交，就不再访问 arXiv。
3. 否则运行 `daily.py --off-peak`：有新列表就处理、校验、提交。
4. `AUTO_PUSH=true` 时推送。上次没推成的也在这时补推。

检测不会重叠：上一次没结束，下一次就顺延。一次运行超过 1 小时会被终止。失败后，同一天的下一次检测接着上次的进度做；远程有了新提交，或者到了第二天，没提交的半成品会丢弃。

当天最后一次检测后还没有文章，会查 arXiv 的 `/catchup` 页：当天没有发布就算正常，发布了却没处理就报失败。

## 3. 状态和监控

容器的健康状态就是告警信号：**连续失败约 20 分钟后变成 `unhealthy`**，下一次检测成功后恢复。偶尔失败一次、下一次就成功的不会触发。

`/data/status.json`（`arxiv-daily status` 也输出它）：

| 字段 | 含义 |
|---|---|
| `state` | `ok` 或 `failing` |
| `error`、`failing_since` | 失败原因和开始时间 |
| `checked_at`、`next_check_at` | 上次和下次检测 |
| `heartbeat_at` | 至少每 5 分钟更新，运行期间除外；超过 2 小时没更新也算不健康 |
| `head`、`unpushed` | 最新提交，以及等待推送的提交数 |

详细输出在 `docker logs` 和 `/data/cache/arxiv_daily.log`。校验的警告只写在日志里，不算失败。

## 4. 手动操作

| 命令 | 作用 |
|---|---|
| `docker exec arxiv-daily arxiv-daily status` | 查看状态 |
| `docker exec arxiv-daily arxiv-daily run` | 立即检测一次，不管是不是高峰时段 |
| `docker exec arxiv-daily arxiv-daily run --date 2026-12-25` | 用存档的列表页重做某一天，已有的文章会被覆盖 |
| `docker exec arxiv-daily arxiv-daily push` | 推送等待中的提交（`AUTO_PUSH=false` 时用） |

- **某天失败，第二天才处理**：列表页如果已经存档，用 `run --date` 补；没有存档的目前补不了。
- **报告冲突（`conflict`）**：等待推送的提交和远程的改动冲突，程序不会丢掉它。在 `/data/repo` 里手动 rebase 并推送后恢复。
