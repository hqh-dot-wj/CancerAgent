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
