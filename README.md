# CancerAgent

CancerAgent 企业智能体平台仓库（当前处于基础工程底座与模型网关核心演进阶段，同时暂保留仓库原有的前端粒子演示页）。

## 仓库结构

仓库包含企业智能体平台主体与独立演示页两部分，彼此互不依赖：

| 路径                                               | 说明                                                                                                                                                                          |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `backend/`                                         | 后端模块化单体（FastAPI、SQLAlchemy 2 Async、Celery、PostgreSQL + pgvector、Redis），当前已实现基础设施底座 `core` 与模型网关 `model_hub`，其余业务模块处于接口占位或演进阶段 |
| `frontend/`                                        | 前端 pnpm workspace，包含管理后台 `apps/admin`、用户端 `apps/portal`，以及共享包 `packages/api-client`、`shared`、`auth`、`chat-ui`                                           |
| `executor/`                                        | 工具执行服务（独立部署，规划集成 gVisor / microVM 沙箱）                                                                                                                      |
| `store/`                                           | 工具与技能仓库（`store/backend` 与 `store/web`，独立部署）                                                                                                                    |
| `protos/`                                          | `executor` 的 gRPC 契约定义                                                                                                                                                   |
| `deploy/`                                          | 本地与部署基础设施配置（Docker Compose、Nginx、出网控制等）                                                                                                                   |
| `docs/`                                            | 平台架构与设计文档（总体架构见 [docs/architecture.md](docs/architecture.md)，接口契约见 `docs/api/openapi.json`）                                                             |
| `scripts/`                                         | 工程检查与 Git 钩子校验脚本                                                                                                                                                   |
| `antigravity-particles.html`、`mintday/`、`tools/` | 原粒子动效与交互工作区单文件演示页及配套调试脚本                                                                                                                              |

## 环境依赖

- Python 3.13（使用 `uv` 管理，`backend`、`executor`、`store/backend` 各自执行 `uv sync`）
- Node.js 24（见 `.nvmrc`）与 `pnpm` 10
- Docker（用于本地 PostgreSQL、Redis、MinIO 等依赖及集成测试）

## 常用开发与检查命令

### 本地基础设施与契约生成

```bash
make dev-infra-up      # 启动本地依赖容器
make dev-infra-down    # 停止本地依赖容器
make gen-proto         # 生成 backend 与 executor 的 gRPC 代码
make gen-api           # 导出 OpenAPI 契约并生成前端 api-client 类型
make install-hooks     # 安装 pre-commit 与 commit-msg 钩子
```

### 质量检查

```bash
make check-backend     # 后端 lint、类型检查、架构边界与单测
make check-frontend    # 前端 lint、格式、类型检查、测试与构建
make check-executor    # executor 检查与测试
make check-store       # store 检查与测试
```

Windows 环境也可运行：`pwsh scripts/check.ps1 -Target backend|frontend|executor|store`。更多开发约定与编码规范见 [AGENTS.md](AGENTS.md)。

## 粒子演示页说明（历史保留）

主文件为 `antigravity-particles.html`，可直接用浏览器打开，地址后加 `?gui=true` 可显示粒子调参面板：

- `mintday/demo.html`：预览动效的单独页（`?t=秒` 可定格），主文件里的 `#tpl-preview` 由它同步。
- `tools/embed-preview.mjs`：将 `mintday/demo.html` 同步进 `antigravity-particles.html`。
- `tools/verify-embed.mjs`：对预览面板进行定格检查与交互校验。
- `tools/compare.mjs`、`tools/diff.mjs`、`tools/video/`、`tools/particles/`、`tools/screenshot/`：视频抽帧、像素对比与 CDP 截图工具（需 Node 24 与默认路径 Chrome）。
