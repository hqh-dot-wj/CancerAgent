# 身份认证与权限审计 v1 实现设计

调研与原理见 [docs/research/iam-permission.md](../research/iam-permission.md)。本文是实现的唯一依据：多个 agent 并行开发时，接口、规则、文件归属都以本文为准。

## 0 已定决策

| 问题 | 决定 |
| --- | --- |
| 角色 | 不写死在代码里：角色、角色权限、角色绑定都在数据库。权限码目录在代码里（`app/iam/permissions.py`），角色只能勾选目录里的码 |
| 部门授权 | 向下继承：授给部门的资源权限和角色，下级部门成员同样拥有（闭包表 `user_group_closure`） |
| 管理员看内容 | 能管不能看：`*.manage_any` 只给 授权 / 转移 / 删除 并让资源出现在管理列表（详情页的基本信息也给，内容不给）；看内容要 `*.read_any`（默认不给任何角色），或先给自己授权（留审计） |
| 全员 | 支持授权给全员（`subject_type=everyone`，`subject_id='*'`），需要 `iam.grant.everyone` |
| 等保三级 | 暂不做三员分立等要求 |
| 超级管理员 | 唯一的系统角色 `role_super_admin`：不可编辑、不可删除，隐含全部权限码和全部资源动作；只能绑定给个人、只能由超级管理员授予或撤销；任何时候至少保留一个启用中的超级管理员；第一个由命令行创建 |
| 认证 | 从简：管理员建账号 + 初始密码（只显示一次，首次登录强制改密）；不做注册、找回密码、OIDC |

## 1 代码结构与归属

带「骨架」的文件已经写好。其余文件每个只属于一个 agent，**只能改自己名下的文件**；需要改别人的文件（含骨架）时不要动手，在最终报告里写明要改什么、为什么。

### 1.1 后端 `backend/`

| 文件 | 归属 | 内容 |
| --- | --- | --- |
| `app/core/config.py` | 骨架 | 会话、密码、锁定配置 |
| `app/core/audit.py` | 骨架 | 审计表、`AuditEvent`、`AuditSink`、`SqlAuditSink`、`record_audit` |
| `app/core/pagination.py` | 骨架 | `CursorPage`（含 total）、`keyset_after`、`capped_count` |
| `app/core/request_context.py` | 骨架 | `client_ip`、`user_agent` |
| `app/iam/permissions.py` | 骨架 | 权限码目录、级别、资源动作映射、默认角色 |
| `app/iam/ports.py` | 骨架 | 记录类型与存储协议 `IamStore`、`SessionStore` |
| `app/iam/tables.py` | 骨架 | ORM 表 |
| `app/iam/principal.py` | 骨架 | `Principal`、`load_effective_access`、`can_manage_account`、`StorePrincipalLoader` |
| `app/iam/deps.py` | 骨架 | 请求级事务、存储装配、当前登录人、`require_permission`、`require_super_admin`、`record_denial` |
| `app/iam/errors.py` | 骨架 | 错误构造函数 |
| `app/iam/schemas/common.py` | 骨架 | `UserBrief`、`GroupBrief`、`RoleBrief`、`SubjectOut` |
| `app/iam/subjects.py` | 骨架 | `describe_subjects`、`describe_users`、`group_paths`、`user_brief` 等主体展示信息 |
| `app/iam/accounts.py` | 骨架 | `load_managed_user`（目标存在、非本人、层级）、`ensure_super_admin_remains`（加锁后确认不是最后一个） |
| `tests/helpers/iam_app.py` | 骨架 | 路由测试公共装配 `build_iam_app`、登录助手、`FakeResolver` |
| `app/core/errors.py` 的 `problem_response` | 骨架 | 返回 problem 响应而不抛异常（让请求事务照常提交） |
| `app/iam/router.py` | 骨架（集成时由主控补 include） | 路由汇总 |
| `tests/helpers/audit_memory.py` | 骨架 | `MemoryAuditSink` |
| `tests/integration/conftest.py` | 骨架 | `pg_url`、`pg_engine`、`pg_session`、`pg_session_factory` |
| `app/iam/repo/`（包） | A1 数据 | `SqlAlchemyIamStore` |
| `migrations/versions/20261220_0002_iam_and_audit.py` | A1 数据 | 建 IAM 表、改审计表、只追加触发器、种子角色 |
| `tests/helpers/iam_memory_store.py` | A1 数据 | `InMemoryIamStore` |
| `tests/helpers/iam_store_contract.py` | A1 数据 | 存储契约测试用例（内存与 SQL 共用） |
| `app/iam/passwords.py` | A2 认证基础 | Argon2id、密码策略、初始密码 |
| `app/iam/sessions.py` | A2 认证基础 | `RedisSessionStore` |
| `app/core/csrf.py` | A2 认证基础 | CSRF 中间件 |
| `tests/conftest.py` | A2 认证基础 | 给 `FakeAsyncRedis` 补集合等命令 |
| `pyproject.toml`、`uv.lock` | A2 认证基础 | 加 `argon2-cffi` |
| `app/iam/authz.py` | A3 授权引擎 | 纯函数：资源动作、可授级别、授权修改规则 |
| `app/iam/visibility.py` | A3 授权引擎 | 列表可见性 SQL 条件 |
| `app/iam/resources.py` | A3 授权引擎 | `ResourceRef`、`ResourceResolver`、资源注册表 |
| `app/iam/resource_deps.py` | A3 授权引擎 | `authorize_resource`、`batch_allowed_actions`、`require_resource` |
| `app/iam/audit_query.py`、`app/iam/schemas/audit.py`、`app/iam/api/audit.py` | A4 审计查询 | 审计查询、导出 |
| `app/iam/auth_service.py`、`app/iam/auth_limits.py`、`app/iam/usernames.py`、`app/iam/bootstrap.py`、`app/iam/schemas/auth.py`、`app/iam/api/auth.py`、`cli.py` | B1 登录 | 登录、退出、me、改密、命令行；登录与改密限流；用户名规则 |
| `app/iam/user_service.py`、`app/iam/group_service.py`、`app/iam/directory_service.py`、`app/iam/schemas/{users,groups,directory}.py`、`app/iam/api/{users,groups,directory}.py` | B2 用户部门 | 用户、部门、成员、会话管理、选人、按 id 批量查姓名 |
| `app/iam/role_service.py`、`app/iam/schemas/roles.py`、`app/iam/api/roles.py` | B3 角色 | 角色、权限目录、角色绑定 |
| `app/iam/grant_service.py`、`app/iam/schemas/grants.py`、`app/iam/api/grants.py` | B4 资源授权 | 资源授权、转移所有者 |
| `app/main.py`、`app/iam/service.py`、`app/model_hub/router.py`、`tests/security/test_security_baseline.py`、部署文件 | 主控集成 | 装配、下线静态令牌、模型中心切换到会话权限 |

各 agent 的测试文件以 `tests/{unit,security,integration}/test_iam_<领域>_*.py` 命名，归属同上；测试替身放 `tests/helpers/`，文件名带自己的领域前缀。

### 1.2 前端 `frontend/`

| 范围 | 归属 |
| --- | --- |
| `packages/api-client`、`packages/shared`、新包 `packages/auth`、管理后台外壳（路由、守卫、布局、登录、改密、403、404）、`apps/admin/src/components/common/` | F1 |
| 选人组件 `components/iam/`（SubjectPicker、SubjectLabel、`subject.ts`）、`api/directory.ts`、`composables/useSubjectSearch.ts`、`packages/shared/src/format.ts`、全局与 `locales/iam/` 文案 | 主控 |
| 用户页 `views/iam/UsersView.vue` 及其子组件、`api/users.ts`、`locales/users/` | F2 |
| 部门页、角色页 `views/iam/{Groups,Roles}View.vue` 及其子组件、`api/{groups,roles}.ts`、`locales/{groups,roles}/` | F3 |
| 审计页、`components/audit/`、`components/grant/`（ResourceGrantPanel、LevelSelect）、下载模块、前台登录 | F4 |

## 2 权限语义

### 2.1 当前登录人

`Principal` 每个请求重新装配（`StorePrincipalLoader`）：

- `group_ids` = 直属部门 + 全部上级部门；
- `permissions` = 本人和这些部门绑定的全部角色的权限码并集，再与目录取交集（目录里删掉的码自动失效）；
  - 经部门得到的权限码只认 `GROUP_BINDABLE_PERMISSIONS` 里的。绑定和改角色时已按 2.5 检查过，这里再兜一次底，数据万一不一致也不会多给权限。
- 本人直接绑定了 `role_super_admin` 即 `is_super_admin`，`has()` 恒为真；经部门得到的超级管理员角色不算。

用户停用或删除后，下一个请求就会 401，并清掉他的全部会话。

### 2.2 资源动作（`app/iam/authz.py`）

`allowed_actions(principal, ref, granted_level)`：

1. 超级管理员：该类资源的全部动作（`ACTION_LEVEL[type]` 的全部键）。
2. 有效级别 = 是所有者（`ref.owner_id == principal.user_id`）时为 `OWNER`，否则为授权表里本人 / 所在部门（含上级）/ 全员 三类主体的最高级别。
3. 动作 = `ACTION_LEVEL[type]` 中要求级别 ≤ 有效级别的动作。
4. 持有 `TYPE_MANAGE_PERMISSION[type]`（`tool.manage` / `model.manage`）：并入该类资源全部动作。
5. 持有 `MANAGE_ANY_PERMISSION[type]`：并入 `MANAGE_ANY_ACTIONS`（授权、转移、删除）。
6. 持有 `READ_ANY_PERMISSION[type]`：并入 `READ_ANY_ACTIONS`（查看）。

没有任何动作时，资源对他「不存在」，返回 404；有其他动作但缺所需动作时返回 403。

### 2.3 列表可见性（`app/iam/visibility.py`）

`visible_condition(principal, type, *, id_column, owner_column, action=None)` 返回 SQLAlchemy 条件，由资源模块拼进自己的列表查询：

- `action=None`（管理列表）：超级管理员、或持有该类的 manage_any / read_any / type_manage 权限 → `true()`；否则 所有者 或 存在任一主体级别 ≥ 该类最低可授级别 的授权。
- 指定 action：按 2.2 的规则推出「哪些人整类可见」→ `true()`；否则 所有者（动作要求 ≤ OWNER 时）或 存在级别 ≥ 要求级别 的授权（要求级别为 OWNER 的动作只匹配所有者）。
- 授权子查询用 `(subject_type, subject_id) IN (...)` 匹配 `principal.subjects()`。

另提供 `VisibleScope`（不透明包装），资源模块的列表仓储函数以它为必填参数，漏写过滤时 mypy 报错。

### 2.4 授权修改规则

- 能改授权 = 对资源有 `grant` 动作。
- 「完全授权人」：超级管理员、所有者、持有该类 manage_any 或 type_manage 权限的人 —— 可授该类全部可授级别（`GRANTABLE_LEVELS[type]`），可改、可删任何一行。
- 非所有者的「管理」级被授权人：只能授 < 管理 的级别；不能修改或删除别人的「管理」行；可以删除自己那一行。
- 授给全员需要 `iam.grant.everyone`；不能授给所有者本人；被授权的用户必须启用中，部门必须存在。
- 所有者只能转移（需要 `transfer` 动作），新所有者必须是启用中的用户；原所有者保留「管理」级授权；新所有者原有的授权行删除。
- 每次变更写审计 `iam.grant.set` / `iam.grant.remove` / `iam.resource.transfer`。

### 2.5 角色规则（`app/iam/role_service.py`）

- 超级管理员角色（`is_system`）不能改、不能删（409 `SYSTEM_ROLE_IMMUTABLE`）。
- 防提权：非超级管理员新建、修改、删除角色时，涉及的权限码（修改时为改前 ∪ 改后）必须是自己有效权限的子集（403 `PRIVILEGE_ESCALATION`）；分配、撤销角色时，该角色的权限码也必须是自己权限的子集。
- 未知权限码 400 `UNKNOWN_PERMISSION`。
- 绑定到部门：角色的权限码必须全部在 `GROUP_BINDABLE_PERMISSIONS` 里（409 `GROUP_BINDING_NOT_ALLOWED`）；已绑定部门的角色，修改后的权限码也必须满足（409 `GROUP_BINDING_CONFLICT`）。
- 超级管理员角色：只能由超级管理员授予或撤销（403 `SUPER_ADMIN_ONLY`），只能绑定给用户；撤销后启用中的超级管理员不能为 0（409 `LAST_SUPER_ADMIN`）。
- 不能改自己的角色（403 `SELF_MODIFICATION_FORBIDDEN`）。
- 给用户分配或撤销角色时，还要满足 2.6 的账号层级规则。
- 并发：改角色、删角色、分配给部门都先锁角色行（`get_role(..., for_update=True)`），锁住之后再读权限码、数部门绑定。
  - 「给角色加上不能授予部门的码」和「把角色分配给部门」同时发生时排队执行，后一个按前一个提交后的结果判断。

### 2.6 账号管理规则（`app/iam/user_service.py`）

- 层级：只能管理权限不高于自己的账号（`can_manage_account(actor, load_effective_access(target))`），否则 403 `TARGET_OUTRANKS_ACTOR`。适用于编辑、停用、启用、解锁、重置密码、删除、查看和强制下线会话、改角色。
- 不能对自己停用、删除、重置密码（403 `SELF_MODIFICATION_FORBIDDEN`，自己改密走 `/api/auth/v1/password`）。
- 停用或删除超级管理员后，启用中的超级管理员不能为 0（409 `LAST_SUPER_ADMIN`）。
- 停用：先把状态改为停用，再清掉全部会话（顺序见 3.1 最后一段：并发的登录读到的是已停用）。重置密码：生成新初始密码、强制改密、清零失败次数和锁定、清掉全部会话。
- 删除：若他在任一已注册资源类型上是所有者，必须带 `transfer_to`（409 `TRANSFER_REQUIRED`，detail 给出数量）；`transfer_to` 必须是启用中的其他用户（400 `INVALID_TRANSFER_TARGET`）。同一事务里：转移全部资源 → 移出全部部门 → 删除他的角色绑定和资源授权 → 软删除 → 清会话。
- 用户名：去首尾空白后转小写，`^[a-z0-9][a-z0-9._-]{2,63}$`；重复 409 `USERNAME_TAKEN`。

### 2.7 部门规则（`app/iam/group_service.py`）

- 同级部门不能重名（409 `GROUP_NAME_TAKEN`）。
- 移动部门不能移到自己或自己的下级下面（409 `GROUP_CYCLE`）。
  - 先取部门树锁，再读子树、判断成环：并发的互相移动排队，后一个返回 409，不会因闭包表冲突报 500。
- 非超级管理员不能移动自己所在的部门或它的任一上级（403 `SELF_MODIFICATION_FORBIDDEN`，记 `authz.denied`）：整棵子树会改为继承新上级的角色和资源授权。
- 移动的审计摘要带 `affected_members`：整棵子树去重后的成员数，达到计数上限时另带 `affected_members_capped`。
- 加入、移出成员要过 2.6 的账号层级规则：有一人权限高于操作人就整批 403 `TARGET_OUTRANKS_ACTOR`。
  - 按这批人有效权限的并集一次判断（`load_combined_access`），查询次数与人数无关。
- 不能把自己加入或移出部门（403 `SELF_MODIFICATION_FORBIDDEN`）。

### 2.8 名称规则（`app/iam/schemas/names.py`）

用户显示名、部门名、角色名、角色描述共用一份规则，违反时 422 `VALIDATION_ERROR`：

- NFC 规范化后去首尾空白，入库的、唯一约束比较的都是规范化后的值；长度上限按规范化之后算。
  - 不用 NFKC：它会把全角标点折成半角，中文名称里的「（）：」会变样。
- 拒绝不可见字符和控制字符：Cc、Cf（含零宽字符、双向控制符）、Zl、Zp、Co、Cs，报错列出码位（最多 5 个）。
- 部门名不能含斜杠及形似斜杠的字符（`/`、`／`、U+2044、U+2215、U+29F8、U+2571）：前端用「 / 」拼部门路径。
- 角色描述允许换行，`\r\n`、`\r` 统一成 `\n`。
- 有下级部门或成员时不能删除（409 `GROUP_NOT_EMPTY`）；删除时同事务删除该部门的角色绑定和资源授权。

### 2.9 资源类型（`ResourceType`，`app/iam/permissions.py`）

各资源模块的解析器统一在 `app/resolvers.py` 登记，api（`app/main.py`）和 worker（`app/runtime/deps.py`）共用这一份，`tests/unit/test_resource_registration.py` 查两边一致。没登记的类型一律按「不存在」处理（404）。

| 类型 | 解析器 | 所有者 | 说明 |
| --- | --- | --- | --- |
| `knowledge_base` | `app/knowledge/resources.py` | 有 | — |
| `agent` | `app/agent/resources.py` | 有 | 只返回 `active` 的智能体；`publish` 是「编辑」级，`logs`、`api_key` 是「管理」级；删除时同一事务删掉授权行 |
| `model` | `app/model_hub/resources.py` | 无 | 模型和路由共用：ID 以 `mdl_` 开头的是模型，`mrt_` 开头的是路由。停用的照样返回，管理员还能改它的授权。可授的只有「使用」，改授权要 `model.manage`。删除模型、路由时同一事务删掉授权行 |
| `tool` | `app/toolhub/resources.py` | 无 | 停用、吊销的照样返回，管理员还能改它的授权，能不能调用由 toolhub 另查。可授的只有「使用」，改授权要 `tool.manage`。删除工具时同一事务删掉授权行 |

- **`tool.install`**（M4）：从仓库安装、升级、切换版本，以及立即同步仓库。只是全局权限码，不对应资源动作，也不因为有 `tool.manage` 就带上：能注册 MCP 服务，不等于能装第三方代码。迁移 0013 给仍带 `tool.manage` 的内置管理员角色补上。装好以后，启用、配置、授权照旧看 `tool.manage`（store-v1.md 7.7）。
- **默认授权**：新建模型、路由、注册工具或从仓库安装包时，在同一事务里授给全员「使用」，新建的审计摘要里记 `default_grant`；迁移 0010 给已有的模型和路由补上同样的行。要限制某个模型或工具，在它的授权里移除全员，再授给指定的部门。
- **列表过滤**：模型、路由、知识库、工具的列表接受 `action=use`，只返回当前登录人能用的。模型和路由的列表带 `action=use` 时只要登录，返回的字段不含供应商、凭据和单价；持有 `model.manage` 的人看到全部。工具的列表带 `action=use` 时也只要登录，返回的字段不含服务地址和凭据提示（toolhub-v1.md 9.2）。
- **用到模型时查「使用」**：
  - 智能体发布、回滚，以及每次运行开始时的复查（agent-v1.md 第 13.3、13.4 节）；
  - 知识库新建、修改时选的 OCR、重排、图片理解、查询改写模型，发起换模型时目标空间的模型；
  - 命中测试、评测作业、合成评测、生成关联问题里自选的模型；不自选、用库上配的时不查；
  - 没有使用权时，发布报 `MODEL_NOT_USABLE`，知识库的接口返回 403 `PERMISSION_DENIED`。

## 3 认证

### 3.1 登录 `POST /api/auth/v1/login`

1. 用户名归一化（去空白、转小写）。
2. 按 IP 限流，只计失败（`app/iam/auth_limits.py`，桶 `login:ip:{ip}`，容量 20，每 15 秒回 1 个）：
   - 开头只查看桶里还有没有令牌（`TokenBucketLimiter.peek`，不扣减），没有 → 429 `TOO_MANY_ATTEMPTS`；
   - 结果是 `INVALID_CREDENTIALS`（用户不存在、密码错）时才扣一个；成功、停用、锁定都不扣，免得同一出口 IP 的办公室早上集中登录时被整体挡住；
   - 并发请求可能略超上限，可以接受：按账号锁定才是主防线。
3. 查用户。不存在、已删除、无密码：做一次假校验（拉平耗时）→ 401 `INVALID_CREDENTIALS`「账号或密码错误」。
4. 占名额：先占名额再校验，由存储一条语句原子完成（`reserve_login_attempt`）。已锁定（`locked_until > now`）：没有名额、不校验密码 → 429 `ACCOUNT_LOCKED`「账号已锁定，请稍后再试或联系管理员」。否则失败次数先 +1；达到 `login_max_failures` 时 `locked_until = now + login_lockout_seconds` 并把计数清零。占名额时账号已被删除，按第 3 步处理。每个锁定周期最多真正校验 `login_max_failures` 次密码，并发请求也一样。
5. 密码错 → 401 `INVALID_CREDENTIALS`（触发锁定的那一次也是，之后的请求才回 429）。
6. 密码对但已停用：和成功一样清零失败次数和锁定 → 403 `ACCOUNT_DISABLED`「账号已停用，请联系管理员」。

第 5、6 步用的是占名额时锁住的那一行的密码哈希和状态，不用第 3 步读到的：两次读之间改密、重置、停用可能已经提交。登录事务持有行锁直到提交，会话也在提交前建好；并发的改密、重置、停用要改同一行，只能等登录提交，之后它们吊销全部会话时会带上这个新会话。
7. 成功：需要时重算哈希；失败次数清零、`locked_until` 置空、记录登录时间和 IP；吊销请求里带来的旧会话（防会话固定）；建新会话并下发 Cookie；返回 `MeOut`。

失败分支也要把失败次数和审计提交进库：登录接口对这些分支**直接返回 problem 响应而不是抛异常**，这样请求级事务正常提交。problem 响应体与全局错误处理器一致（`application/problem+json`，含 `request_id`）。

每个分支写审计 `auth.login`，失败时 outcome=failure、带 error_code；用户不存在时 actor_type=anonymous。

- 尝试的用户名：归一化后符合用户名规则才记 `{"username": name}`；不符合的多半是把密码误填进了用户名框，只记 `{"username_valid": false, "length": n}`。
- `TOO_MANY_ATTEMPTS` 按 IP、`ACCOUNT_LOCKED` 按账号走 `record_denied` 节流，每分钟一条：刷一个已锁的账号不会把只追加的审计表写满。

### 3.2 会话（`app/iam/sessions.py`）

- 令牌：`secrets.token_urlsafe(32)`，只出现在 Cookie 里；服务端只存它的 SHA-256 十六进制摘要（即 `session_id`）。
- Redis：`iam:sess:{session_id}` 存 JSON（user_id、created_at、last_seen_at、ip、user_agent），TTL = min(闲置超时, 绝对有效期剩余)；`iam:sess:user:{user_id}` 是该用户的 session_id 集合。
- `resolve_session`：取不到、超过绝对有效期、超过闲置超时 → None（并删除）。有效时，距上次续期超过 60 秒才写回 last_seen_at 并续期，避免每个请求都写 Redis。
- 列表读取用 MGET 一次取回，不在循环里逐个 await；过期的集合成员在新建会话时顺手清理。
- 新建会话的 SET 会话键、SADD 索引、EXPIRE 索引放在同一个 MULTI/EXEC 里：任何时刻，有效的会话一定在索引里。
  - 「全部下线」先 SMEMBERS 取快照再删，以取快照的那一刻为界：之前建好的会话必被删掉；之后才建好的属于新登录，下一次「全部下线」照样找得到。
- Redis 不可用时登录失败、已登录请求失败（不放行）。

### 3.3 Cookie

名称 `settings.resolved_session_cookie_name()`（Secure 时为 `__Host-ap_session`）；`HttpOnly`、`Secure`（`settings.session_cookie_is_secure()`）、`SameSite=Strict`、`Path=/`、不设 Domain、`Max-Age = session_ttl_seconds`。退出时用同样属性、`Max-Age=0` 清除。

### 3.4 CSRF（`app/core/csrf.py`，纯 ASGI 中间件）

对 `/api/` 下除 `/api/open/` 外的 POST、PUT、PATCH、DELETE：

- 有 `Sec-Fetch-Site` 时必须是 `same-origin`；
- 没有 `Sec-Fetch-Site` 但有 `Origin` 时，Origin 必须在允许列表（`settings.cors_origin_list()` 加请求自身的 origin）；
- 必须带非空 `X-Requested-With` 请求头（前端 api-client 自动加 `X-Requested-With: fetch`）；
- 不满足 → 403 `CSRF_REJECTED`「请求来源校验失败」，problem JSON。

### 3.5 密码（`app/iam/passwords.py`）

- Argon2id（argon2-cffi）：memory_cost=19456 KiB、time_cost=2、parallelism=1；PHC 字符串存储；校验和哈希放到线程里执行，不阻塞事件循环。
- 设置和校验前都做 Unicode NFKC 归一化。
- 策略：长度 ≥ `password_min_length`（默认 15，最低 8）且 ≤ 128；不能等于用户名；不能在内置弱密码表里（不区分大小写）；不能全是同一个字符；允许空格和中文；不要求字符种类组合，不强制定期更换。违反 → 400 `PASSWORD_POLICY_VIOLATION`，detail 说明哪一条。
- 初始密码：`secrets` 生成、易读字符（去掉 0/O/1/l/I），按 4 个一组用 `-` 连接，总长不低于策略最小长度。

### 3.6 `/me` 与改密

- `GET /api/auth/v1/me`（允许待改密状态）返回 `MeOut`：`user{id, username, display_name, email}`、`permissions`（有效权限码，排序；超级管理员为全部）、`is_super_admin`、`must_change_password`、`password_policy{min_length, max_length}`。
- `POST /api/auth/v1/password`（允许待改密状态）`{current_password, new_password}`：当前密码错 400 `INVALID_CURRENT_PASSWORD`；新密码校验策略、不能与当前相同；成功后清除强制改密、吊销该用户全部会话、为当前浏览器建新会话并下发 Cookie，返回 204。
- 处于待改密状态时，其他所有需要登录的接口返回 403 `PASSWORD_CHANGE_REQUIRED`（`current_principal` 已实现），前端据此跳改密页。

### 3.7 命令行（`cli.py`）

- `create-superadmin --username U [--display-name N]`：用户名已存在则拒绝；生成初始密码只打印一次；强制改密；绑定超级管理员；审计 `iam.bootstrap.super_admin`（actor_type=system）。
- `reset-password --username U`：生成新初始密码只打印一次；强制改密、解锁、吊销全部会话；审计 `iam.user.reset_password`（actor_type=system）。

## 4 审计

- 动作名：`auth.login`、`auth.logout`、`auth.password.change`；`iam.user.create|update|disable|enable|unlock|reset_password|delete`；`iam.session.revoke`；`iam.group.create|update|move|delete`、`iam.group.member.add|remove`；`iam.role.create|update|delete|bind|unbind`；`iam.grant.set|remove`、`iam.resource.transfer`；`audit.log.export`；`authz.denied`；`iam.bootstrap.super_admin`。模型中心沿用 `model_hub.*`。
- 类别 category：`auth`、`iam`、`authz`、`audit`、`model_hub`。
- 成功的写操作用 `AuditSink.record`（同事务）；失败、拒绝用 `record_detached` / `record_denied`。登录失败因为直接返回响应、事务会提交，用 `record` 即可；例外是 `TOO_MANY_ATTEMPTS`、`ACCOUNT_LOCKED`，走 `record_denied` 节流（见 3.1）。
- 安全相关的 409 / 400 业务拒绝，记一条被拒动作的 failure 审计，带上错误码（`app.core.audit.record_rejection`）。
  - 独立事务写入，请求回滚也不丢；同一人对同一对象的同一动作、同一错误码每分钟只记一条。
  - 已覆盖：`SYSTEM_ROLE_IMMUTABLE`、`GROUP_BINDING_NOT_ALLOWED`、`GROUP_BINDING_CONFLICT`、`LAST_SUPER_ADMIN`、`INVALID_TRANSFER_TARGET`。
  - `LAST_SUPER_ADMIN` 在撤销角色绑定、改用户角色、停用用户、删除用户四处都记；`INVALID_TRANSFER_TARGET` 在单个资源转移所有者和删除用户时转移名下资源两处都记，资源列是被操作的用户，summary 带 `transfer_to`。
  - 重名这类普通冲突（`GROUP_NAME_TAKEN`、`ROLE_NAME_TAKEN`）不记。
- summary 只放 id、改了哪些字段、非敏感字段的前后值；**绝不放密码、令牌、哈希、初始密码**。
- 表只追加：迁移里建触发器，拒绝 UPDATE、DELETE、TRUNCATE。
- 本期不做按月分区和过期清理，保留期策略见调研文档。

## 5 接口清单

统一约定：错误 RFC 9457；列表用 `CursorPage`（`items`、`next_cursor`、`has_more`、`total`、`total_capped`），`limit` 1–100 默认 20，`total` 最多数到 10000；时间均为 UTC ISO 8601。

### 5.1 登录 `/api/auth/v1`（B1）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| POST | `/login` | 公开 | `LoginIn{username, password}` | 200 `MeOut`，Set-Cookie |
| POST | `/logout` | 公开 | — | 204，清 Cookie |
| GET | `/me` | 登录（允许待改密） | — | `MeOut` |
| POST | `/password` | 登录（允许待改密） | `PasswordChangeIn{current_password, new_password}` | 204，Set-Cookie |

### 5.2 用户、会话、选人 `/api/admin/v1/iam`（B2）

| 方法 | 路径 | 权限码 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/users` | `iam.user.read` | 查询参数 q（匹配用户名、姓名、邮箱）、status、group_id、include_descendants（默认 true）、role_id、cursor、limit | `CursorPage[UserOut]` |
| POST | `/users` | `iam.user.create` | `UserCreateIn{username, display_name, email?, group_ids[]}` | 201 `UserCreatedOut{user, initial_password}` |
| GET | `/users/{user_id}` | `iam.user.read` | — | `UserOut` |
| PATCH | `/users/{user_id}` | `iam.user.update` | `UserUpdateIn{display_name?, email?, group_ids?}` | `UserOut` |
| POST | `/users/{user_id}/disable` | `iam.user.disable` | — | `UserOut` |
| POST | `/users/{user_id}/enable` | `iam.user.disable` | — | `UserOut` |
| POST | `/users/{user_id}/unlock` | `iam.user.disable` | — | `UserOut` |
| POST | `/users/{user_id}/reset-password` | `iam.user.reset_password` | — | `InitialPasswordOut{initial_password}` |
| DELETE | `/users/{user_id}` | `iam.user.delete` | 查询参数 transfer_to | 204 |
| GET | `/users/{user_id}/sessions` | `iam.session.read` | — | `list[SessionOut]` |
| DELETE | `/users/{user_id}/sessions/{session_id}` | `iam.session.revoke` | — | 204 |
| DELETE | `/users/{user_id}/sessions` | `iam.session.revoke` | — | 204 |
| GET | `/directory/search` | `iam.directory.read` | 查询参数 q（1–64，只匹配用户名、姓名）、limit（1–50，默认 20） | `list[SubjectOut]` |
| GET | `/directory/users` | 只要求登录 | 查询参数 ids（可重复，1–100 个，去重） | `list[UserNameOut]` |

- `UserOut`：id、username、display_name、email、status（active / disabled）、locked、must_change_password、is_super_admin、last_login_at、created_at、groups（`GroupBrief[]`，直属）、roles（`RoleBrief[]`，直接绑定）。
- `SessionOut`：session_id、created_at、last_seen_at、ip、user_agent、current（是否当前请求的会话）。
- 选人结果：启用中的用户（detail 为用户名）和部门（detail 为上级路径，如「研发中心 / 平台部」）；不返回「全员」，由前端在有权限时自行加这一项。
- 按 id 批量查姓名（knowledge-admin-v2.md 第 2.5 节）：界面上把上传人、创建人、提交人等 id 显示成姓名用。
  - `UserNameOut`：id、display_name、username、status，不返回邮箱；
  - 已停用的用户照样返回；不存在、已删除的不返回，前端退回显示 id；按请求里第一次出现的顺序返回；
  - 只要求登录：结果和审计里能看到的操作人姓名是同一类信息，不含联系方式；路由覆盖测试按「挂了守卫」（authenticated）计；
  - 实现在 `app/iam/directory_service.py`，复用存储端口已有的 `list_users_by_ids`（默认不含已删除，含停用；SQL 版一条 `IN` 查询），契约用例 `list_users_by_ids_keeps_disabled_and_drops_deleted` 两套存储都跑。

### 5.3 部门 `/api/admin/v1/iam`（B2）

| 方法 | 路径 | 权限码 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/groups` | `iam.group.read` | — | `list[GroupOut]`（全量，前端建树） |
| POST | `/groups` | `iam.group.manage` | `GroupCreateIn{name, parent_id?, sort_order?}` | 201 `GroupOut` |
| PATCH | `/groups/{group_id}` | `iam.group.manage` | `GroupUpdateIn{name?, sort_order?, parent_id?}`（parent_id 显式传 null 表示移到顶层） | `GroupOut` |
| DELETE | `/groups/{group_id}` | `iam.group.manage` | — | 204 |
| GET | `/groups/{group_id}/members` | `iam.group.read` | 查询参数 include_descendants（默认 false）、q（只匹配用户名、姓名）、cursor、limit | `CursorPage[MemberOut]` |
| POST | `/groups/{group_id}/members` | `iam.group.manage` | `MembersAddIn{user_ids[1..200]}` | 204 |
| DELETE | `/groups/{group_id}/members/{user_id}` | `iam.group.manage` | — | 204 |

`GroupOut`：id、name、parent_id、sort_order、member_count（直属）。`MemberOut`：id、username、display_name、status。

### 5.4 角色 `/api/admin/v1/iam`（B3）

| 方法 | 路径 | 权限码 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/permissions` | `iam.role.read` | — | `list[PermissionOut{code, label, group}]`（目录顺序） |
| GET | `/roles` | `iam.role.read` | — | `list[RoleOut]` |
| POST | `/roles` | `iam.role.manage` | `RoleCreateIn{name, description, permissions[]}` | 201 `RoleOut` |
| PATCH | `/roles/{role_id}` | `iam.role.manage` | `RoleUpdateIn{name?, description?, permissions?}` | `RoleOut` |
| DELETE | `/roles/{role_id}` | `iam.role.manage` | — | 204 |
| GET | `/roles/{role_id}/bindings` | `iam.role.read` | — | `list[BindingOut]` |
| POST | `/roles/{role_id}/bindings` | `iam.role.assign` | `BindingIn{subject_type: user 或 group, subject_id}` | 204 |
| DELETE | `/roles/{role_id}/bindings/{subject_type}/{subject_id}` | `iam.role.assign` | — | 204 |
| PUT | `/users/{user_id}/roles` | `iam.role.assign` | `UserRolesIn{role_ids[]}` | `UserRolesOut{roles: RoleBrief[]}` |

- `RoleOut`：id、name、description、is_system、permissions（排序；超级管理员为空数组，前端按 is_system 显示「全部权限」）、user_count、group_count、created_at、updated_at。
- `BindingOut`：subject（`SubjectOut`）、granted_by（`UserBrief`，可空）、granted_at。

### 5.5 资源授权 `/api/admin/v1/iam/resources/{resource_type}/{resource_id}`（B4）

| 方法 | 路径 | 资源动作 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/grants` | grant | — | `GrantListOut` |
| PUT | `/grants` | grant | `GrantIn{subject_type, subject_id, level}` | `GrantOut` |
| DELETE | `/grants/{subject_type}/{subject_id}` | grant | — | 204 |
| POST | `/transfer` | transfer | `TransferIn{new_owner_id}` | 204 |

- `GrantListOut`：resource{resource_type, resource_id, name}、owner（`UserBrief`，无所有者的资源为 null）、my_actions、grantable_levels（整数数组）、can_grant_everyone、items（`GrantOut[]`）。
- `GrantOut`：subject（`SubjectOut`）、level、granted_by（可空）、granted_at、editable、removable（按 2.4 对当前登录人计算）。
- 资源类型未注册或资源不存在 → 404 `RESOURCE_NOT_FOUND`。错误码：`LEVEL_NOT_GRANTABLE`（403）、`GRANT_TO_OWNER`（400）、`SUBJECT_NOT_FOUND`（404）、`INVALID_TRANSFER_TARGET`（400）。

### 5.6 审计 `/api/admin/v1/audit`（A4）

| 方法 | 路径 | 权限码 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/logs` | `audit.log.read` | 查询参数 actor（操作人姓名模糊或 id 精确）、category、action、outcome、resource_type、resource_id、since、until、cursor、limit | `CursorPage[AuditLogOut]` |
| GET | `/logs/export` | `audit.log.export` | 同上（无 cursor、limit） | `text/csv` |

- `AuditLogOut`：id、at、actor_id、actor_type、actor_name、action、category、outcome、error_code、resource_type、resource_id、resource_name、summary、ip、user_agent、request_id、trace_id。按 at 倒序、id 倒序翻页。
- 导出：UTF-8 带 BOM（Excel 直接打开不乱码）；最多 50000 行；流式输出；单元格以 `= + - @` 制表符或回车开头时前面加 `'`（防 CSV 公式注入）；导出本身写审计 `audit.log.export`（summary 记录筛选条件）。

## 6 前端

### 6.1 共享包

- `@agent-platform/api-client`：`ProblemDetail` 加 `request_id`；所有请求自动带 `X-Requested-With: fetch`；`createApiClient` 增加 `onUnauthorized`、`onForbidden` 回调（拿到 problem 后调用，再照常抛错）。
- `@agent-platform/shared`：`can(actions, action)`、`hasPermission(permissions, code)`；`AppRouteMeta` 去掉写死的 `roles`，改为 `perm?: string`（任一权限码字符串）和 `public?: boolean`。
- `@agent-platform/auth`（新包，不依赖 Element Plus，前后台共用）：`useSessionStore`（Pinia：me、permissions、isSuperAdmin、has(code)、fetchMe、login、logout、changePassword；接口函数由应用注入）、`installAuthGuard(router, options)`（未登录跳登录页带 redirect，待改密跳改密页，缺权限跳 403）、`<Can perm>` / `<Can :actions action>`、`useCan()`、`filterMenuRoutes(routes, has)`、`safeRedirect(target, fallback)`（只接受站内相对路径，拒绝 `//`、协议、反斜杠）。权限只放内存，不写 localStorage；窗口重新获得焦点和收到 403 时重新拉 `/me`。

### 6.2 管理后台页面

| 路由 | 页面 | 进入权限 |
| --- | --- | --- |
| `/login` | 登录 | 公开 |
| `/password` | 修改密码（首次登录强制） | 登录 |
| `/iam/users` | 用户列表 + 详情抽屉（资料、部门、角色、会话） | `iam.user.read` |
| `/iam/groups` | 部门树 + 成员表 | `iam.group.read` |
| `/iam/roles` | 角色列表 + 权限勾选 + 成员 | `iam.role.read` |
| `/audit` | 审计日志 | `audit.log.read` |
| `/403`、`/:pathMatch(.*)*` | 无权限、不存在 | 公开 |

页面内按钮用 `<Can perm>` 控制：没有权限的按钮直接不显示；只有「状态不允许」（如已停用用户的「停用」）才置灰。确认弹窗：停用、重置密码、删除用户（选择转移对象）、转移所有者、授权给全员、移除自己的授权、授予或撤销超级管理员、删除角色、删除部门。界面遵循全局约定：页头只有标题、计数只在分页条、筛选不加字段标签、不写操作说明、空态一句话。

### 6.3 组件

| 组件 | 位置 | 说明 |
| --- | --- | --- |
| StatusTag | `components/common/` | 颜色 + 短词 |
| CursorTable + `useCursorList` | `components/common/`、`composables/` | 游标翻页（上一页靠前端游标栈），分页条显示「共 N 条」或「共 10000+ 条」 |
| FilterBar | `components/common/` | 筛选行，占位文字即字段名 |
| ConfirmAction | `components/common/` | 按钮 + 二次确认，风险说明写在确认框里 |
| EmptyState | `components/common/` | 「暂无××」 |
| OnceSecretDialog | `components/common/` | 只显示一次的初始密码，带复制 |
| SubjectPicker、SubjectLabel | `components/iam/` | 选用户 / 部门（/ 全员） |
| LevelSelect、ResourceGrantPanel | `components/grant/` | 级别只列 grantable_levels；知识库、智能体详情的「授权」页签，模型抽屉和路由的授权抽屉 |
| AuditList | `components/audit/` | 审计表格，可固定筛选条件复用到资源详情 |

## 7 工程约束（所有 agent）

- **钩子**：每次用 Edit / Write 改 `.py` 会自动跑代码形状检查，改前端源码会自动跑 ESLint；被拦了就改代码。不得修改 `scripts/hooks/`、基线、`eslint.config.mjs`、`eslint-suppressions.json`、`.pre-commit-config.yaml`、`.github/workflows/`、`.claude/settings.json`；不得新增 `# shape: allow`；不用 `# noqa`、`type: ignore`、`eslint-disable` 绕过结构规则。改文件优先用 Edit / Write（用脚本改文件不会触发钩子，改完必须手动跑检查）。
- **后端形状规则**：文件 ≤ 500 行、函数 ≤ 60 行、循环嵌套 ≤ 2 层（推导式也算）；函数体里的数字只允许 0、1、-1、2，其余用命名常量（HTTP 状态码用 `http.HTTPStatus`）；名字以 get / list / find / fetch / load / select / is / has / count / check / query / search / exists 开头的函数不能写库、写缓存（commit、flush、add、delete、set、expire 等）；不能在循环里 `await` 名为 session / store / repo / cache / client / redis / storage 的对象的方法，改成批量。ruff：复杂度 ≤ 10、return ≤ 6、分支 ≤ 10、参数 ≤ 8、语句 ≤ 40、位置参数 ≤ 4、嵌套块 ≤ 4、行宽 100；mypy strict。
- **前端形状规则**：嵌套深度 ≤ 4、复杂度 ≤ 10、文件 ≤ 400 行、函数 ≤ 60 行、语句 ≤ 30、参数 ≤ 4、回调嵌套 ≤ 3；源码里数字只允许 -1、0、1、2；查询命名的函数不能调用 post / put / patch / delete / setItem / removeItem / clear。
- **只检查自己的文件**：`uv run ruff check <文件>`、`uv run ruff format <文件>`、`uv run mypy app`（别人文件里的错误不要修，写进报告）、`uv run pytest <测试文件>`、`uv run lint-imports`。不要对整个仓库跑 `ruff format .` 或 `--fix`。
- **测试**：单测（`@pytest.mark.unit` / `security`）不依赖数据库、Redis、网络，存储用 `InMemoryIamStore`，审计用 `MemoryAuditSink`，Redis 用 `FakeAsyncRedis`；集成测试（`@pytest.mark.integration`）用 `tests/integration/conftest.py` 的夹具，Docker 不可用时自动跳过。
- **路由测试**：用一个只挂自己路由的 `FastAPI()` 加 `register_error_handlers`，通过 `app.dependency_overrides` 替换 `get_iam_store`、`get_session_store`、`get_audit_sink`，`app.state.settings` 用 `tests/conftest.py` 的 `test_settings`。不要改 `app/main.py`。
- **注释与文档字符串**用中文，简短，说明为什么；不加装饰性分隔线以外的花哨格式。
- 不做 git 操作，不启动或停止 Docker 等服务。

## 8 第一批产出（第二批照此使用）

以代码为准，这里只列第二批要用到的入口。

### 8.1 公共装配与骨架

- **路由测试**统一用 `tests/helpers/iam_app.py`：`async with build_iam_app(router, settings=test_settings) as h:`。
  - `h.login_as(username, permissions=..., super_admin=..., group_ids=..., must_change_password=...)` 返回 `LoggedIn(user, client, token, session_id)`。
  - `h.create_user(..., password=...)` 只建用户（给了 password 就是真 Argon2 哈希，可走登录接口）；`h.login(user)` 直接建会话。
  - `h.store`（`InMemoryIamStore`）、`h.audit`（`MemoryAuditSink`）、`h.sessions`（`RedisSessionStore`）、`h.redis`（`FakeAsyncRedis`）。
  - `h.resolver(ResourceType.X).add(ResourceRef(...))` 注册假资源；`h.client(csrf_header=False)` 测 CSRF 拒绝。
  - 默认挂 CSRF 中间件，客户端默认带 `X-Requested-With`；单测里用到数据库会话会直接报错。
- **路由前缀**：每个 `app/iam/api/*.py` 定义自己的 `router = APIRouter(prefix=..., tags=[...])`，前缀写全（如 `/api/admin/v1/iam`），主控集成时原样 include。
- **账号检查**：`app/iam/accounts.py`。
  - `load_managed_user(store, actor, user_id, allow_self=False)` → `ManagedUser(user, access)`，依次给出 404 `USER_NOT_FOUND`、403 `SELF_MODIFICATION_FORBIDDEN`、403 `TARGET_OUTRANKS_ACTOR`。
  - `ensure_super_admin_remains(store, managed)`：停用、删除超级管理员或撤销其超级管理员角色前调用（内部先 `lock_super_admins()` 再计数），不足时 409 `LAST_SUPER_ADMIN`。
- **拒绝审计**：`record_denial(request, audit, principal, error_code=..., summary=..., resource_type=..., resource_id=..., resource_name=...)`。业务规则导致的 403（`TARGET_OUTRANKS_ACTOR`、`PRIVILEGE_ESCALATION`、`SUPER_ADMIN_ONLY`、`SELF_MODIFICATION_FORBIDDEN`、`LEVEL_NOT_GRANTABLE`）也用它记一条。
- **审计行的资源列**：IAM 对象用 `resource_type` = `user` / `group` / `role`，`resource_id` 为其 id，`resource_name` 为显示名；资源授权用资源自己的类型和 id。
- **不抛异常的错误返回**：`app.core.errors.problem_response(request, AppError(...))`。
- **主体展示**：`app/iam/subjects.py` 的 `describe_subjects`（批量，含已删除用户）、`describe_users`（granted_by 等操作人）。

### 8.2 认证基础（A2）

- `app/iam/passwords.py`：
  - `hash_password`、`verify_password(hash, plain)`（坏哈希返回 False）、`needs_rehash`、`dummy_verify`（用户不存在时拉平耗时）；
  - `password_policy_violation(password, username=, min_length=)` 返回中文原因或 None；
  - `generate_initial_password(min_length)`；`MAX_PASSWORD_LENGTH = 128`。
- `app/iam/sessions.py`：
  - `RedisSessionStore.from_settings(client, settings)`；
  - `session_id_for_token(token)` 把 Cookie 里的令牌换成 session_id（登录时吊销旧会话、判断「当前会话」都用它）；
  - `revoke_session(session_id)` 不按用户限定，按用户吊销单个会话前先用 `list_user_sessions(user_id)` 确认归属；
  - Redis 客户端要支持 `pipeline(transaction=True)`（新建会话用 MULTI/EXEC，见 3.2）。
- `app/core/redis.py`：`TokenBucketLimiter.peek(bucket_id, ...)` 只查看不扣减，登录限流开头用它（见 3.1）。
- `app/core/csrf.py`：`CSRFMiddleware`。浏览器带 `Sec-Fetch-Site` 时必须同源：前端只能经同源反向代理访问 API。

### 8.3 授权引擎（A3）

- `app/iam/authz.py`（纯函数）：`allowed_actions`、`grantable_levels(p, ref, granted)`、`is_full_granter(p, ref)`、`can_set_grant(p, ref, granted, existing=, new_level=)`、`can_remove_grant(p, ref, granted, existing=)`、`required_level`。
- `app/iam/resource_deps.py`：
  - `require_resource(type, param, action)`：资源类型固定的接口用。
  - `require_path_resource(type_param, id_param, action)`：资源类型也从路径取，供 5.5 使用。
  - `require_listed_resource(type, param)`：详情页的基本信息用（知识库、智能体的 `GET /{id}`），有任一动作就放行，即能在管理列表里看到它；一个也没有 404，不记拒绝审计。只有 `*.manage_any` 的人靠它打开详情页去授权、转移、删除，草稿、文档这些内容仍要 view。标签是 `resource:<类型>:listed`。
  - 三者都返回 `AuthorizedResource(ref, actions, granted)`；`granted` 是本人各主体的最高授权级别（不含所有者身份），算可授级别、能否改删授权行时直接用。
  - `authorize_resource(...)` 是服务层复核单个资源用的。
  - `batch_allowed_actions(principal, store, refs)` 一次只能算一类资源。
- `app/iam/resources.py`：
  - `ResourceResolver.transfer_all_owned(owner_id, new_owner_id) -> list[str]` 返回被转移的资源 id，随后用 `GrantStore.delete_subject_resource_grants(新所有者, [(类型, id), ...])` 一次删掉新所有者在这些资源上原有的授权行（可跨类型）；
  - `count_owned(owner_id)`；
  - `BoundResourcesDep` 列出已注册的类型。

### 8.4 审计查询（A4）

- `GET /api/admin/v1/audit/logs`：时间范围左闭右开（since 含、until 不含），不带时区按 UTC。
- 导出：超过 50000 行静默截断。

### 8.5 集成（主控）

- `app/main.py`：
  - lifespan 里挂 `iam_store_factory = SqlAlchemyIamStore`、`iam_sessions = RedisSessionStore`；
  - 建应用时挂 `iam_resources = ResourceRegistry()`，资源模块启动时往里登记；
  - 中间件运行顺序为 RequestContext → CORS → CSRF → 路由；未传 settings 时 CSRF 也照样校验；
  - `app/iam/router.py` 汇总 `app/iam/api/*` 的路由。
- 静态管理员令牌 `ADMIN_API_TOKEN` 与 `app/iam/service.py` 已下线。
- 模型中心按权限码鉴权：
  - 预设、模型、路由、向量空间的列表要 `model.read`；
  - 供应商列表（含凭据前缀与内网节点地址）、连通性测试和全部写操作要 `model.manage`。
- 路由覆盖测试 `tests/security/test_iam_route_coverage.py`：每个 `/api/` 接口要么挂了 IAM 守卫，要么登记在 `PUBLIC_API_ROUTES`。
- 完整应用的测试用 `tests/helpers/iam_app.attach_iam_test_state(create_app(...), settings=...)`。
- 整机端到端 `tests/integration/test_iam_app_e2e_pg.py`：
  - 环境：迁移建出的真实 PostgreSQL，加真实 Redis；Redis 优先用 `TEST_REDIS_URL`，没有时用 testcontainers 拉起。
  - 覆盖：跑 `create_app` 的完整 lifespan，验证命令行建超管、首次改密、部门继承、停用即下线、锁定、CSRF、审计导出。
  - 其余测试都是手搭应用、用 FakeAsyncRedis，只有这一个验证真实装配。
- 迁移入口 `migrations/env.py` 和命令行一样用 Selector 事件循环：psycopg 异步模式不支持 Windows 默认的 Proactor 循环。
- 「部门不存在」统一用 `app/iam/errors.groups_not_found`。部门、用户、角色三个服务共用它，code 和标题只有一处定义。
- 部署：
  - Nginx 用 `$remote_addr` 覆盖 `X-Forwarded-For`；
  - uvicorn 加 `--proxy-headers`，只信任 `FORWARDED_ALLOW_IPS` 里的代理。
- 路由遍历：FastAPI 0.168 起 `include_router` 不再把子路由复制进 `app.routes`，而是挂一个包装对象。
  - 遍历整个应用的接口要用 `fastapi.routing.iter_route_contexts(app.routes)`；只取 `app.routes` 里的 `APIRoute` 会漏掉所有 include 进来的接口。
  - 覆盖测试还会断言至少找到一个接口，并检查公开名单里的每一项都存在且没挂守卫。
- 前端共享件（主控）：
  - `SubjectPicker`：v-model 始终是 `SubjectOut[]`；props 为 types、allow-everyone、multiple、exclude、searcher。
    - 默认用选人接口搜索，没有 `iam.directory.read` 时调用方不渲染它。
    - 多选时每选中一个就收起下拉，焦点留在输入框，接着输入能搜下一个。Element Plus 默认不收，下拉会盖住弹窗底部的按钮。
    - 页面有别的读权限时传 searcher 换数据源：删除用户时选接收人走 `views/iam/users/transferTargets.ts`，按 `iam.user.read` 只搜正常状态的用户。
  - `GroupTreeSelect`：部门树选择，`buildGroupTree`、`subtreeIds`、`groupPath` 与它同处 `components/iam/`。
    - 编辑部门时用 excludeSubtreeOf 排除自己及下级。
    - 和 `SubjectPicker` 一样，把占位文字同时设为 aria-label；占位文字不是字段名时（上级部门的「无」）另传 `ariaLabel`。
  - `SubjectLabel`：显示图标、名称和 detail。
  - `subject.ts`：`subjectKey`、`userBriefSubject` 等。
  - `useSubjectSearch`：中止上一次搜索，只认最新一次的结果。
  - 选人接口的 `type` 参数可选 user 或 group。
  - `@agent-platform/shared` 的 `formatDateTime`、`formatDate`、`EMPTY_VALUE`。
- 页面交付后合并的重复（主控）：
  - `api/page.ts` 的 `toCursorPage`：后端分页里 `next_cursor`、`total` 可缺省，用户、审计、部门成员三个列表都经它收敛成 `useCursorList` 要的形状。
  - `components/common/confirm.ts` 的 `confirmed`、`confirmThenRun`：程序式二次确认。
    - `ConfirmAction` 按钮、部门菜单里的删除、授权面板的风险确认、授予或撤销超管的确认，都用这一份。
    - 确认后在框里执行的那种，失败默认弹错误提示。
  - 后台的 `problemMessage` 直接调 api-client 的 `describeProblem`，与前台同一套规则。
  - 后台改密页的新密码检查用 `@agent-platform/auth` 的 `newPasswordIssue`、`confirmMismatch`、`DEFAULT_PASSWORD_POLICY`，与前台一致。
  - 组件测试的挂载工具放在 `src/testing/`：`mount`、`signIn`、`flush`、`findByText`、`menuItemOf` 等，部门、角色、审计、授权面板的测试共用。
    - `probeTableColumns()` 按 Element Plus 的方式（`{row:{}, column:{}, $index:-1}`）试调用每一列的默认插槽，断言不抛错：有表格的组件都用它测一遍。
- 前端审查后合并的共享件（主控）：
  - `@agent-platform/shared` 的 `nameIssue(value, { multiline?, path? })` → `'invisible' | 'slash' | null`：名称规则的前端版本，口径与后端 2.8 一致。
    - 首尾空白按 Python `str.strip()` 的字符集去掉，不用 `String.prototype.trim`：后者会去掉首尾的 U+FEFF，后端却按格式字符拒绝。
    - 部门名、角色名和描述、显示名的表单在提交时校验，原因显示在字段下；后台的 `components/iam/names.ts` 的 `nameIssueText` 把结果换成文案。
  - `@agent-platform/api-client` 的 `problemCode(error)`：取错误码，替代各处手写的 `instanceof ProblemDetailError`。
    - `describeProblem` 遇到没有 code 的响应（网关返回的 HTML 错误页等）显示 `errors.unknown`，不再显示写死的中文标题或 statusText。
  - 后台 `api/problem.ts` 的 `fieldProblem(error, code)`：是这个错误码就返回文案挂到字段下，否则弹提示；部门、角色弹窗的重名处理用它。
  - `composables/useLatestLoad`：整块数据（不分页的列表、详情）的加载状态，只采纳最后一次加载，新请求中止上一个，卸载时也中止。部门页、角色页、角色绑定、会话页签、资源授权面板共用。
  - `composables/useDebounced` 与 `INPUT_DEBOUNCE_MS = 300`：搜索框、筛选的防抖统一用它（审计筛选原来是 400ms，一并改为 300ms）。
  - `composables/useSignOut`：退出并回登录页；顶部用户菜单和强制改密页的「退出登录」共用。
  - `components/common/HiddenSubmit`：放进表单的不可见提交按钮。弹窗的按钮在 #footer（表单外）时，多输入框的表单按回车要靠它才会提交。
  - `components/common/TagListInput`：条目输入（标签、同义词、相似问法、字符串数组），条目可删，单条长度和条数有上限，按 NFKC、不分大小写去重。原在 `views/knowledge/`，智能体调试面板也要用，挪到这里。
  - `useCursorList.reset()` 一开始就回到第 1 页：改筛选后加载失败，「重试」请求的是新条件的第 1 页。
- 错误码文案按归属放：
  - 通用码放全局 `errors`；
  - 账号与主体类放 `locales/iam/`：USER_NOT_FOUND、GROUP_NOT_FOUND、ROLE_NOT_FOUND、SUBJECT_NOT_FOUND、SELF_MODIFICATION_FORBIDDEN、TARGET_OUTRANKS_ACTOR、LAST_SUPER_ADMIN、PRIVILEGE_ESCALATION、INVALID_TRANSFER_TARGET；
  - 其余放各页面自己的文案目录；
  - `PERMISSION_DENIED`、`PASSWORD_POLICY_VIOLATION` 不配前端文案：前者后端按场景给不同标题，后者 detail 里写了原因，都由前端直接显示。
- 已知重复：`packages/api-client` 的 `request()` 与下载模块各有一份 problem 解析。
  - 原因：前端 ESLint 的 suppressions 文件给 `request()` 登记了复杂度、魔法数字各一条违规，违规减少也会报 unused suppressions。
  - 等维护者清理这两条 suppressions 后再合并。
