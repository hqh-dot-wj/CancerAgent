# 部署与隔离配置（deploy）

本目录存放平台各可部署单元与隔离边界的基础设施配置（对应 `docs/architecture.md` 第 6、11、14 章）：

- `compose/`：Docker Compose 编排（PostgreSQL + pgvector、Redis、对象存储、platform、executor、store）
- `nginx/`：静态资源（admin-web / portal-web）托管与 API / SSE 反向代理配置
- `gvisor/`：gVisor（runsc）沙箱运行时配置
- `egress/`：出口代理（Smokescreen）拒绝的网段

## Worker 与队列

- api、worker、beat 共用 `backend/Dockerfile` 的镜像，worker 和 beat 换启动命令：
  - worker：`celery -A worker.celery_app:celery_app worker`；
  - beat：`celery -A worker.celery_app:celery_app beat`，全局只起一个。
- worker 不带 `-Q` 时消费 `backend/worker/celery_app.py` 里 `TASK_QUEUES` 的全部队列：`default`、`ingest-parse`、`ingest-embed`、`ingest-ocr`、`runtime`。
- 按队列拆开扩容时用 `-Q` 指定，每个队列都要有 worker 消费。任务型智能体的运行在 `runtime` 队列，没人消费时运行一直停在 `queued`。
- Windows 上开发 worker 加 `--pool=solo`。

## 身份认证与审计的部署要点

- **初始化**：
  1. 先执行 `alembic upgrade head`，迁移会建表并播种内置角色；
  2. 再执行 `python cli.py create-superadmin --username <用户名>` 建第一个超级管理员；
  3. 初始密码只打印一次，首次登录必须修改。
- **反向代理信任**：
  - `FORWARDED_ALLOW_IPS` 填 nginx 所在的地址或网段。compose 部署时给网络固定一个网段，这里填该网段。
  - 不要对外发布 api 的 8000 端口。
  - staging/prod 留空或填 `*` 时后端拒绝启动。
  - 配错时后端日志会提醒一次「X-Forwarded-For 没被采信」。这时审计 IP 会失真，按 IP 的登录限流也会退化成全站共用一个桶。
- **跨域与 Cookie**：
  - staging/prod 的 `CORS_ALLOW_ORIGINS` 只能是 https 来源。
  - 会话 Cookie 在 staging/prod 自动带 Secure，并使用 `__Host-` 前缀。
- **数据库账号**：迁移账号和运行账号建议分开。
  - 原因：`audit_log` 的「只追加」由触发器保证，表的所有者可以关掉触发器再删改记录。
  - 做法：运行账号不做表的所有者，对 `audit_log` 只授予 `SELECT`、`INSERT`。
  - 需要防篡改证据时，再把审计同步到外部只追加的存储。
- **请求体上限**：
  - nginx 默认 1m，登录类接口 16k。
  - 知识库上传走预签名直传对象存储，不经过 nginx 和 API，所以不受这个上限影响。
- **对象存储对浏览器可达**：
  - 存储在内网时，配 `S3_PUBLIC_ENDPOINT_URL` 为浏览器能访问的地址（https）；后端读写仍走 `S3_ENDPOINT_URL`。
  - 存储桶要允许管理后台来源的跨域 POST（CORS：`AllowedOrigins` 为管理后台域名，`AllowedMethods` 含 `POST`）。
  - 用本机 MinIO 开发时，默认放行所有来源，不用配。

## 工具中心的出网

设计见 `docs/design/toolhub-v1.md` 第 5 节。MCP 工具、HTTP 请求节点和知识库的网页抓取都经出口代理出网。

- **出口代理**：用 [Smokescreen](https://github.com/stripe/smokescreen)，部署在执行区。
  - `EGRESS_PROXY_URL` 填 `http://主机:端口`。staging/prod 必填，不配时后端拒绝启动。
  - 拒绝的网段同 `egress/whitelist.conf` 的 `DENY_CIDR`，每个网段一个 `--deny-range`。
  - 要放行的内网网段同时写进代理的 `--allow-range` 和后端的 `TOOLHUB_PRIVATE_CIDRS`，两边一致。
  - 明文 http 的内网目标经代理转发时，代理看得到请求头：关掉代理的请求头日志。
  - 端口和按域名的放行在平台侧做（`TOOLHUB_ALLOWED_PORTS`、管理后台的出网白名单），代理侧先不配。
- **本地开发**：
  - 不配 `EGRESS_PROXY_URL` 时直连，后端按解析出的 IP 连接，防 DNS 重绑定。
  - 要连代理调试时起 compose 的 egress profile：`docker compose -f deploy/compose/docker-compose.dev.yml --profile egress up -d smokescreen`，再填 `EGRESS_PROXY_URL=http://127.0.0.1:4750`。
- **内网服务**：
  - 自签证书的服务：`TOOLHUB_CA_BUNDLE` 填 CA 证书文件的路径，api 和 worker 都要能读到。
  - 目标 IP 全部在 `TOOLHUB_PRIVATE_CIDRS` 里时才允许 http，其余只允许 https。
- **定时任务**：beat 每 5 分钟取一次到期的工具同步工具列表（`app.toolhub.tasks.sync_due_tools`），在 `default` 队列。

## 工具执行服务 executor

设计见 `docs/design/executor-v1.md`：部署第 3 节，清理 5.6，开发环境第 12 节。

- **主机**：独立主机（执行区），只跑 Docker Engine、runsc、executor 和沙箱出口代理（M3.2）。能访问 `docker.sock` 就等于宿主 root，不放别的服务。
  - 宿主关掉 swap；`/etc/docker/daemon.json` 按 `gvisor/daemon.json.example` 注册 `runsc`、`runsc-egress` 两个运行时。
  - systemd 管 executor：用户 `executor`，在 docker 组；在 `executor/` 目录下跑 `python -m app.serve`。
  - `ExecStartPre` 按标签强删上一个进程留下的沙箱容器：`ExecStartPre=/bin/sh -c 'docker ps -aq --filter label=agentplatform.managed=1 | xargs -r docker rm -f'`。
- **executor 的设置**（前缀 `EXECUTOR_`，全表见设计第 3 节）：
  - `APP_ENV=prod` 或 `staging` 时只能用 `SANDBOX_RUNTIME=runsc`；`RUNTIME_IMAGE` 写成 `…@sha256:…`。
  - `RUNSC_MIN_RELEASE`：钉住的 runsc 发布日期（`YYYYMMDD`），和 CI 用同一个；`RUNSC_PATH` 默认 `/usr/local/bin/runsc`。
  - mTLS：`TLS_CERT_FILE`、`TLS_KEY_FILE` 是 executor 的服务端证书；`TLS_CLIENT_CA_FILE` 只放签发平台客户端证书的 CA。
  - `HOST`、`PORT` 默认 `127.0.0.1:8001`，对平台开放时改成内网地址。
  - 安全基线或自检不过时拒绝启动，日志里列出原因。`/readyz` 返回自检结果和各池的空闲数，没就绪时是 503。
  - 停机（SIGTERM）时最多等 30 秒在途请求，再删掉全部沙箱容器。
- **平台连 executor**（后端 `backend/app/core/config.py`）：
  - `EXECUTOR_BASE_URL`：默认 `http://localhost:8001`，只能写 `http(s)://主机[:端口]`；staging、prod 必须是 https。
  - `EXECUTOR_CLIENT_CERT`、`EXECUTOR_CLIENT_KEY`：平台的客户端证书和私钥，要配就两个都配；staging、prod 必填。签发它的 CA 就是 executor 的 `EXECUTOR_TLS_CLIENT_CA_FILE`。
  - `EXECUTOR_CA_BUNDLE`：签发 executor 服务端证书的 CA，不填用系统的 CA。
  - `EXECUTOR_CONNECT_TIMEOUT_MS`：默认 2000，范围 100–60000。
  - 这几项写在后端的环境里。executor 也用 `EXECUTOR_` 前缀，两边的变量名不重。
- **本地开发**（Docker Desktop，没有 runsc）：
  1. 构建运行镜像：`docker build -f executor/images/python313/Dockerfile -t agent-platform/sandbox-python313:dev executor`。
  2. 起 executor：`docker compose -f deploy/compose/docker-compose.dev.yml --profile executor up -d --build executor`。
     - 开发模式：沙箱容器用 runc（不是 gVisor），不开 mTLS，启动日志和 `/readyz` 里写着 `runtime=runc`。
     - 只对本机开放 `127.0.0.1:8001`，后端用默认的 `EXECUTOR_BASE_URL` 就能连上；状态看 `curl http://127.0.0.1:8001/readyz`。
     - 它会删掉本机上带 `agentplatform.managed=1` 标签的容器，启动时一次，之后每分钟清扫一次。
     - Linux 上 `docker.sock` 属于 docker 组：`DOCKER_SOCKET_GID` 填它的 GID（`stat -c %g /var/run/docker.sock`）。Docker Desktop 上是 0，不用填。
- **sandbox 测试**（要真的 Docker，runc 也行；默认不跑）：
  1. 构建测试镜像。ENTRYPOINT 是假运行器，只读一行请求、写一个结果帧：`docker build --label agentplatform.test=x1 -t agentplatform-x1/fake-runner:test executor/tests/sandbox_image`。
  2. 在 Linux 容器里跑，本机的 `.venv` 不能拿进容器用。Git Bash 里在命令前加 `MSYS_NO_PATHCONV=1`，挂载写成 `C:/…/executor:/src`：

     ```bash
     docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD/executor:/src" -w /src \
       -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e PYTHONDONTWRITEBYTECODE=1 \
       -e EXECUTOR_TEST_RUNTIME_IMAGE=agentplatform-x1/fake-runner:test \
       ghcr.io/astral-sh/uv:python3.13-bookworm-slim \
       uv run --frozen pytest -p no:cacheprovider -m sandbox \
         tests/test_sandbox_docker.py tests/test_sandbox_isolation.py tests/test_sandbox_restart.py
     ```

  - 镜像由 `EXECUTOR_TEST_RUNTIME_IMAGE` 给，没给就跳过。
  - 测试起的容器带 `agentplatform.managed=1` 和 `agentplatform.test=x1`，测完按 ID 删掉；只认这两个标签，别的容器不碰。
