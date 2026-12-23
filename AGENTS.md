# AGENTS.md

给 AI 编码代理（Claude Code、Codex 等）的工作约定。平台架构见 `docs/architecture.md`，粒子演示页的用法见 `README.md`。

## 仓库里有什么

两部分互不依赖。

企业智能体平台（主体）：

| 路径 | 内容 |
| --- | --- |
| `backend/` | 后端模块化单体：FastAPI、SQLAlchemy 2（async）、Celery（`worker/`），PostgreSQL + pgvector、Redis。`app/` 按模块分：core、iam、model_hub、toolhub、knowledge、agent、runtime、conversation、openapi |
| `executor/` | 工具执行服务，独立主机部署（FastAPI + gVisor / microVM 沙箱） |
| `store/backend`、`store/web` | 工具与技能仓库，独立部署 |
| `frontend/` | pnpm workspace：`apps/admin`（管理后台，Element Plus）、`apps/portal`（用户端）；`packages/api-client`（OpenAPI 生成的类型与请求）、`shared`、`auth`、`chat-ui` |
| `protos/` | executor 的 gRPC 契约，`make gen-proto` 生成到 backend 与 executor |
| `deploy/` | 本地依赖的 docker compose、nginx、出网白名单、gVisor 配置；上线步骤见 `deploy/README.md` |
| `docs/` | `architecture.md` 总体架构，`design/` 模块设计（如 `iam-v1.md`），`research/` 调研，`api/openapi.json` 导出的接口契约 |

粒子演示页：`antigravity-particles.html`、`mintday/`、`tools/`、`video/`、`reference/`、`backups/`、`out/`，不在 pre-commit 与 CI 范围内。

## 环境

- Python 3.13，用 uv 管理，backend、executor、store/backend 各自 `uv sync`；Node 24（`.nvmrc`），pnpm 10。
- 集成测试（testcontainers）和本地依赖要 Docker：`make dev-infra-up`、`make dev-infra-down`。
- 后端命令在仓库根目录用 `uv run --directory backend …`，或先进入 `backend/`；账号、密钥、自检类命令见 `backend/cli.py` 开头的说明。
- 仓库统一 LF（`.gitattributes`、`.editorconfig`）。Windows 上用 Python 改文件要写 `write_text(…, newline="\n")`，否则会写成 CRLF，Prettier 报格式错。
- psycopg 的 async 在 Windows 上要 Selector 事件循环：`asyncio.run(…, loop_factory=asyncio.SelectorEventLoop)`。

## 跑检查：一件活写完再验，只验一次

「一件活」是用户的一个要求，或派给子代理的一个任务，不是改动的一处。

一件活：

1. 代码和测试都写完再跑，不要改一处跑一次。相关的测试文件放进一条命令，静态检查也只在这时跑一次，命令见下表。拿不准的逻辑可以先跑那一个用例。
2. 没通过的，只重跑没通过的测试文件，已经通过的不陪跑。
3. 通过之后只改了注释、文档、文案，不再跑。

一项开发（由多件活组成）按这个顺序收尾，每步一次：

1. 写完并合并。
2. 评审一轮。只改真正的缺陷，其余记进设计文档的遗留清单；改完只验改动的部分，不再评审第二轮。
3. 全量检查，只跑有改动的那一侧：只改了前端，就不跑后端全量。
4. 端到端。哪一步不通，修好后从那一步接着走，不从头来。

全量和端到端不要提前到评审之前：评审会改代码，提前跑的都要重来。

多代理协作：

- 子代理只跑自己改动相关的检查，不跑全量，报告里列出跑过的测试文件、每项检查各跑几次。
- 主代理不重跑子代理跑过的测试，合并后直接进上面的收尾。

收尾复核、或环境变了（如刚启动 Docker）确实要重跑全量时，主代理在命令里写上 `AGENT_FULL_CHECK=1`：Bash 写 `AGENT_FULL_CHECK=1 <命令>`，PowerShell 写 `$env:AGENT_FULL_CHECK=1; <命令>`。

| 改了什么 | 跑什么 |
| --- | --- |
| 后端 Python | 在 `backend/` 下跑相关测试文件：`uv run pytest tests/unit/test_x.py tests/security/test_y.py -q`。再跑 `uv run ruff check <文件>`、`uv run ruff format <文件>`；类型检查 `uv run mypy app worker scripts cli.py`，有缓存，不慢 |
| 数据库、Redis、仓储、迁移 | 再加相关的 `tests/integration/test_*_pg.py`，要 Docker |
| 后端接口的请求或响应 | `make gen-api`：重新导出 OpenAPI 并生成前端类型，CI 会查漂移 |
| 仓库后端 `store/backend` | 在 `store/backend/` 下跑相关测试文件、`ruff`、`uv run mypy app scripts`；接口变了跑 `make gen-store-api` |
| 包规则（`packages/rules/`） | 仓库和平台两份逐字节相同，一起改；共用的契约和测试向量在 `docs/api/agentpkg/` |
| 前端 | 在 `frontend/` 下跑测试：`pnpm exec vitest run <测试文件>`，或 `pnpm exec vitest related --run <源文件>`。再跑 `pnpm exec eslint <文件>`、`pnpm exec prettier --check <文件>`，样式跑 `pnpm exec stylelint <文件>`；类型检查按包跑：`pnpm --filter @agent-platform/admin typecheck` |
| `scripts/hooks/` | `uv run --python 3.13 --with pytest pytest scripts/hooks/tests -q` |

- 仓库页面 `store/web` 是单独的项目，测试、ESLint、类型检查都在 `store/web/` 下跑。
- 平台前端的 vitest 只能在 `frontend/` 下跑。配置只在 `frontend/vitest.config.ts`，分 packages、admin、portal 三个 project；在包目录里跑读到的是 `vite.config.ts`，没有 jsdom，结果不可信。
- `vitest related` 会带上所有 import 了这个文件的测试。从包入口转出的模块（如 `@agent-platform/shared` 里的函数）会带出很多测试，这时直接列测试文件更省。
- 全量检查（收尾时）：
  - `make check-backend`、`check-frontend`、`check-executor`、`check-store`；Windows 上也可以用 `pwsh scripts/check.ps1 -Target backend|frontend|executor|store`。
  - 后端集成测试不在 make check 里，单独跑：`uv run --directory backend pytest -m integration`。
- 起 testcontainers 的验证脚本：
  - 在脚本里给等待设超时，并在 `finally` 里停容器。不要靠外部 `timeout` 杀进程，进程被杀，容器就留下了。
  - 自己起的进程、容器按 id 停掉，不碰不是自己起的。

## 代码形状与受保护文件

钩子、pre-commit、CI 都会检查代码形状。

后端：`scripts/hooks/check_code_shape.py`，`tests/` 不查。

- 体量与复杂度：
  - 文件 ≤ 500 行，函数 ≤ 60 行，语句 ≤ 40 条；
  - 圈复杂度 ≤ 10，分支 ≤ 10，return ≤ 6；
  - 嵌套块 ≤ 4，位置参数 ≤ 4。
- 循环嵌套 ≤ 2，循环里不逐条做 I/O。
- 查询函数（`get_`、`list_`、`is_`、`has_`、`count_` 等开头）里不写。
- 函数体里的数字只能是 0、1、-1、2，其余提成模块常量。
- ruff 行宽 100，中文按 2 个字符宽算。

前端：`scripts/hooks/eslint_code_shape.mjs`。

- 体量与复杂度：
  - 文件 ≤ 400 行，函数 ≤ 60 行，语句 ≤ 30 条；
  - 参数 ≤ 4，嵌套 ≤ 4，复杂度 ≤ 10，回调嵌套 ≤ 3。
- 数字只能是 -1、0、1、2。
- stylelint 按 recess-order 排属性顺序。

不通过就改代码，规则和基线由人改：

- 不加 `# noqa`、`# type: ignore`、`eslint-disable`、`@ts-ignore` 这类豁免。
- `code_shape_baseline.json`、`eslint-suppressions.json` 只减不加，CI 会检查。

下列文件只能由人改。需要改时，说明原因交给维护者：

- `scripts/hooks/` 下的检查脚本与基线：`check_code_shape.py`、`code_shape_rules.py`、`code_shape_baseline.json`、`eslint_code_shape.mjs`、`agent_guard.py`；
- `frontend/` 与 `store/web/` 的 `eslint.config.mjs`、`eslint-suppressions.json`；
- `.pre-commit-config.yaml`、`.github/workflows/`、`.claude/settings.json`。

## 后端约定

- 分层：模块之间只调对方的 service。依赖方向由 `backend/pyproject.toml` 的 import-linter 契约强制（如 iam 只依赖 core），说明见 `docs/architecture.md` 第 7 节。
- 错误：统一返回 problem+json，用 `app/core/errors.py` 和各模块 `errors.py` 里的 `bad_request`、`conflict`、`not_found` 等；错误码用大写加下划线。
- 审计：
  - 成功的写操作用 `AuditSink.record`，和业务在同一事务；
  - 被拒绝、失败的用 `record_detached`、`record_denied`、`record_rejection`，独立事务写入，请求回滚也不丢；
  - summary 里不放密码、令牌、哈希。
- 权限：
  - 权限码目录写在代码里（`app/iam/permissions.py`），角色存在库里；
  - 接口用 `require_permission`、`require_resource` 守卫；
  - 新接口要能被 `tests/security/test_iam_route_coverage.py` 覆盖到。FastAPI 0.168 遍历路由要用 `fastapi.routing.iter_route_contexts`。
- 测试：
  - 标记有 unit、security、contract、integration、eval，开了 `--strict-markers`；
  - IAM 存储有内存版和 SQL 版两套实现，行为契约在 `tests/helpers/iam_store_contract.py`，两套都要过。
- 显示名、部门名、角色名统一走 `app/iam/schemas/names.py` 的规则：NFC，拒绝不可见字符。前端对应的是 `@agent-platform/shared` 的 `nameIssue`。
- 改 IAM 时同步更新 `docs/design/iam-v1.md`。

## 前端约定

- 先找共享件，没有再写，清单见 `docs/design/iam-v1.md` 第 8.5 节：
  - `apps/admin/src/components/common`：PageHeader、FilterBar、CursorTable、ConfirmAction、`confirm.ts`、HiddenSubmit 等；
  - `components/iam`：SubjectPicker、GroupTreeSelect 等；
  - `composables`：useCursorList、useLatestLoad、useDebounced、useSubjectSearch、useSignOut；
  - `packages/shared`、`packages/auth`；
  - `packages/api-client`：`problemCode`、`describeProblem`。
- 接口类型来自 `@agent-platform/api-client`，由 OpenAPI 生成，不手写。
- 文案走 i18n：`apps/*/locales` 按领域分目录，zh-CN 与 en 的键必须一致，`plugins/i18n.test.ts` 会查。
- 权限：先用 `useCan` 或 `<Can>` 判断再发请求，不要先拉数据再隐藏。
- 组件测试：
  - 用 `src/testing` 的 `mount`、`signIn`、`flush`、`findByText`、`probeTableColumns`；
  - 等待用 `vi.waitFor`，不写固定时长的等待。

## 界面规范

适用于管理后台和用户端。新写或改动界面时默认遵守，例外要能说出理由。

- 页头只有标题，不写复述标题的说明句；所处位置由面包屑和导航高亮表达。
- 一页里有多个同类区块需要区分时才加区块标题；单表格页不另起「××列表」。
- 计数只出现一次，放在分页条（「共 N 条」）。
- 筛选不加字段标签，占位文字写字段名（「会员等级」「下单时间」），不写「全部」「请选择」。
- 读数只写指标名和数值；副标题只在提供新信息时出现（环比、构成、不同的时间范围）。
- 约束交给控件：范围、格式、可选项用 min/max、选项、掩码表达，不写「可设置范围 1–1000」「格式为…」。
- 不写操作说明（「点击…即可…」）；可发现性靠控件形态：悬停态、图标、光标、分组。
- 风险提示保留但要就近：不可逆、涉及钱或权限的后果写在确认弹窗里或紧贴按钮，不做常驻横幅。
- 空态一句话「暂无××」；需要引导下一步时才附一个操作按钮。
- 状态、类别、单位用颜色加短词表达（「正常」「已封禁」「元」），不加解释句；图例只在图表确有多序列时出现。
- 不加英文眉标、编号、装饰性副标题。

## 提交与沟通

- 提交信息按 Conventional Commits（commit-msg 钩子检查）：
  - 格式：`type(scope): 描述`；
  - type 可选：feat、fix、perf、style、docs、test、refactor、build、ci、chore、revert、wip、types、release；
  - 标题不超过 108 个字符，有正文时和标题之间空一行。
- 用 `make install-hooks` 安装 pre-commit 钩子，不要用 `--no-verify` 跳过。只在用户要求时提交或推送。
- 和用户用中文交流；代码注释、文档用中文。
- 调研、对标只用网络资料和本仓库代码，不参考本机上的其他项目。
