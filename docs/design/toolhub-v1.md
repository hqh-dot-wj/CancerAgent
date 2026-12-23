# 工具中心与 MCP v1 实现设计

| 项 | 内容 |
| --- | --- |
| 范围 | toolhub 模块的后端（M2.3）：远程 MCP 服务的注册、同步与复核，操作与绑定，凭据，出口与地址校验，`ToolhubService` 的实现；工具管理的后台页面 |
| 关联 | [智能体与工作流后端](agent-v1.md) 第 3.3、5.3、7–9 节（共享约定）；[架构设计](../architecture.md) 第 5.2、6、8.2、8.6、9.4、11、12、14 节，ADR-10 至 ADR-12，附录 B；[后台智能体页面](admin-agent-v1.md)；[身份认证与权限](iam-v1.md) |
| 日期 | 2026-12-22 |
| 状态 | 已定稿，M2.3 实现 |

本文是 toolhub 实现的唯一依据。以下内容以 agent-v1.md 为准：

- runtime 与 toolhub 的接口；
- 工具节点、HTTP 请求节点的配置和输出；
- 待处理项和错误码。

本文对这些共享约定的修改建议列在 15.2，已于 2026-12-22 并入 agent-v1.md 和 admin-agent-v1.md。

不在本文范围：

- 仓库安装、签名校验、吊销同步（M4，store-v1.md）；
- 函数工具和 executor（M3，executor-v1.md）；
- 智能体里的工具绑定界面、HTTP 凭据界面，以及画布上工具节点和 HTTP 请求节点的配置面板（admin-agent-v1.md）。这些界面要调的接口在本文第 9 节定。

## 0 已定决策

| 问题 | 决定 |
| --- | --- |
| 传输 | 只接远程 Streamable HTTP（ADR-12）。按 2026-07-28 规范实现，兼容 2025-03-26 至 2025-11-25 带会话的旧服务 |
| 客户端 | 官方 Python SDK `mcp` 2.x，锁文件里是 2.4.0。依赖的下限从 `>=1.6.0` 提到 `>=2.4,<3`，因为要用 v2 的 `Client`。SDK 的 HTTP 客户端是 httpx2，由平台自己构造后传入 |
| 出网 | MCP 和 HTTP 请求节点的流量都经出口代理。平台先校验地址，代理建连时再按解析出的 IP 拦一次 |
| 能访问哪里 | MCP 只能访问注册时填的服务地址（同源）；HTTP 请求节点只能访问平台白名单里的地址 |
| 认证 | M2.3 只支持无、Bearer、自定义请求头三种静态凭据，OAuth 不做（见 15.1） |
| 凭据归属 | MCP 服务的凭据默认在工具上，所有绑定共用，也可以设成每个绑定自带；HTTP 请求节点的凭据按智能体保存，并且绑定目标地址 |
| 密钥 | 信封加密，只写不读，界面和接口只显示脱敏提示 |
| 操作复核 | 注册时管理员看过的操作直接可用；之后新增的、定义变了的，复核前不能调用。模型只看到复核过的定义 |
| 副作用 | 管理员在操作上标记。MCP 的 annotations 只用来给初始值：`readOnlyHint` 为真才默认没有副作用 |
| 确认 | 有副作用的操作一律要确认，绑定不能关；没有副作用的操作，绑定可以设成要确认 |
| 授权 | 工具没有所有者，只授「使用」；新增时默认授给全员（[权限调研](../research/iam-permission.md)已定） |
| ID | 沿用 model_hub 的带前缀写法 `new_prefixed_id`：`tool_`、`bind_`（架构文档的示例就是 `bind_crm_lookup`）、`hcred_`、`egr_`。操作在工具内按名字寻址，没有对外的 ID。引用 agent 的列用 uuid，和 agent-v1.md 第 11 节一致 |

## 1 名词与表

| 名词 | 含义 | 表 |
| --- | --- | --- |
| 工具 | 一个注册过的远程 MCP 服务；M3 起也可以是后台编写的函数工具，M4 起也可以是从仓库装的函数包、技能包 | `installed_tool` |
| 操作 | 工具里可以调用的一项：MCP 的 tool、函数包的操作、技能包的脚本 | `tool_operation` |
| 绑定 | 把工具挂到一个智能体上：启用哪些操作、函数名前缀、要不要确认、可选的自带凭据 | `tool_binding`、`tool_binding_operation` |
| 凭据 | 访问工具或外部接口用的密钥：工具级的、绑定级的、HTTP 凭据 | 前两种存在工具和绑定的行上，HTTP 凭据存在 `http_credential` |
| 白名单 | HTTP 请求节点能访问的地址规则 | `egress_rule` |

「智能体当工具」由 agent 和 runtime 处理，不经过 toolhub。

## 2 数据表

迁移编号用 0011，排在主控的 0010（agent、runtime 的表）之后，编号可以调。表都在 `app/toolhub/tables.py`。

M4 另加的表在 store-v1.md：仓库的同步状态、信任的元数据、目录和版本（6.3，`store_tables.py`），已安装的版本（7.1，`package_tables.py`），技能的工作区（10.1，`skill_tables.py`）。

### 2.1 `installed_tool`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str(64) | 主键，`tool_…` |
| `name` | str(50) | 显示名，全局唯一，规则同 `app/iam/schemas/names.py` |
| `description` | str(500) | 可空 |
| `type` | str(16) | `mcp`；M3.2 加 `function`（新列和新表见 executor-v1.md 10.1），M4 加 `skill` |
| `source` | str(16) | `manual`（后台注册、编写）；M4 加 `store`（仓库安装） |
| `status` | str(16) | `enabled`、`disabled`；`revoked` 只由仓库的吊销同步写入（store-v1.md 6.5） |
| `server_origin` | str(255) | `scheme://host:port`，明文，用于显示、日志和同源校验 |
| `server_url_enc` | text | 完整地址，信封加密。有的托管服务把密钥放在路径里，所以整条地址按密钥处理 |
| `server_url_hint` | str(255) | 脱敏的地址：去掉查询串，路径里长于 16 个字符的段换成 `…` |
| `auth_kind` | str(16) | `none`、`bearer`、`headers` |
| `auth_header_names` | jsonb | `auth_kind = headers` 时的请求头名，1–5 个；值只在密文里 |
| `secret_enc` | text | 工具级凭据，信封加密；`none` 时为空。`shared` 时调用和同步都用它；`per_binding` 时只用于同步和连接测试 |
| `secret_hint` | str(128) | 脱敏提示，如 `Bearer sk-ab…xyz`、`X-Api-Key: ab…yz` |
| `credential_mode` | str(16) | `shared`（默认，所有绑定共用工具级凭据）或 `per_binding`（每个绑定自带） |
| `protocol_version` | str(16) | 上次同步协商出的版本，如 `2026-07-28`、`2025-11-25` |
| `server_discovery` | jsonb | 2026-07-28 的服务对 `server/discover` 的响应，连接时作为 `prior_discover` 传入，省掉每次的探测；旧版服务为空 |
| `server_info` | jsonb | 服务自报的 name、title、version，只用于显示 |
| `timeout_ms` | int | 单次调用的超时上限，工具节点不填超时也用它。默认 30000，取 1000–300000 |
| `max_concurrency` | int | 每个进程同时调用的上限，默认 10，取 1–100 |
| `rate_limit_per_minute` | int | 默认 120，取 1–6000 |
| `sync_status` | str(16) | `ok` 或 `failed` |
| `last_synced_at`、`next_sync_at` | timestamptz | — |
| `sync_failures` | int | 连续同步失败的次数，用来退避 |
| `last_sync_error` | str(512) | 脱敏后的错误 |
| `sync_warnings` | jsonb | 工具级的同步提示，每项 `{code, params}`：操作超过 200 个（`too_many_operations`）、定义不合规被跳过（`definition_skipped`，`params.reason` 见 3.4）。操作级的提示在 `tool_operation.warnings` |
| `last_call_error`、`last_call_error_at` | str(512)、timestamptz | 最近一次调用失败的原因和时间。成功调用不写库 |
| `package_id`、`package_version`、`sha256`、`manifest` | — | 从仓库装的才有，当前版本的（store-v1.md 7.1）；其余为空 |
| `created_by` | str(64) | — |
| `version` | int | 乐观锁，`ETag` 由它生成 |
| `created_at`、`updated_at` | timestamptz | `TimestampMixin` |

索引：`name` 唯一；`status`；`next_sync_at`（部分索引，只含 `status = 'enabled'`）。

### 2.2 `tool_operation`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint | 自增主键，只在库内用 |
| `tool_id` | str(64) | 外键到 `installed_tool`，级联删除 |
| `name` | str(128) | MCP 的 tool name，匹配 `^[A-Za-z0-9_.-]{1,128}$` |
| `position` | int | 服务返回的顺序 |
| `current_definition` | jsonb | 服务最近一次返回的定义：`title`、`description`、`inputSchema`、`outputSchema`、`annotations` |
| `current_hash` | char(64) | `current_definition` 规范化后的 SHA-256 |
| `approved_definition`、`approved_hash` | jsonb、char(64) | 复核过的定义。模型和画布只看它 |
| `review_status` | str(16) | `approved`；`pending`（新出现，没复核过）；`changed`（复核过，之后定义变了）；`removed`（服务上已经没有） |
| `enabled` | bool | 管理员的开关，默认 true |
| `side_effect` | bool | 有外部副作用 |
| `side_effect_source` | str(16) | `annotation` 或 `admin` |
| `warnings` | jsonb | 同步时的提示，见 3.7 |
| `first_seen_at`、`last_seen_at` | timestamptz | — |
| `approved_by`、`approved_at` | str(64)、timestamptz | — |

- 唯一约束：`(tool_id, name)`。
- 规范化：取 `name`、`title`、`description`、`inputSchema`、`outputSchema`、`annotations`，键排序、去掉空白、`ensure_ascii=False`，序列化后算哈希。`icons`、`_meta` 不参与，它们不交给模型。

### 2.3 `tool_binding`、`tool_binding_operation`

`tool_binding`：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str(64) | 主键，`bind_…` |
| `agent_id` | uuid | 不设外键：toolhub 不认识 agent 的表 |
| `tool_id` | str(64) | 外键到 `installed_tool`，`RESTRICT` |
| `alias` | str(16) | 函数名前缀，匹配 `^[a-z][a-z0-9_]{0,15}$`，不以 `_` 结尾；同一个智能体内唯一，创建后不能改 |
| `require_confirmation` | bool | 默认 false。有副作用的操作不看这个开关，一律要确认 |
| `secret_enc`、`secret_hint` | text、str(128) | 绑定自带的凭据，工具设成 `per_binding` 时必填 |
| `config_override` | jsonb | 非密钥配置，留给 M3、M4 的包用；MCP 恒为 `{}` |
| `rate_limit_per_minute` | int | 可空，空表示只受工具级限流 |
| `created_by`、`version`、`created_at`、`updated_at` | — | — |

唯一约束 `(agent_id, alias)`；索引 `tool_id`、`agent_id`。

`tool_binding_operation`：一个绑定启用了哪些操作，以及分到的函数名。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `binding_id` | str(64) | 外键到 `tool_binding`，级联删除 |
| `agent_id` | uuid | 冗余，给唯一约束用 |
| `operation` | str(128) | 操作名 |
| `function_name` | str(64) | 给模型的函数名，生成规则见 7.2 |
| `created_at` | timestamptz | — |

主键 `(binding_id, operation)`；唯一约束 `(agent_id, function_name)`。

架构文档 8.2 里 toolhub 的表已按本文更新。

### 2.4 `http_credential`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str(64) | 主键，`hcred_…` |
| `agent_id` | uuid | 属于哪个智能体 |
| `name` | str(50) | 同一个智能体内唯一，规则同 `names.py` |
| `kind` | str(16) | `bearer`、`basic`、`header` |
| `header_name` | str(64) | `kind = header` 时必填，规则同 5.4 的请求头 |
| `secret_enc`、`secret_hint` | text、str(128) | 信封加密；`basic` 存 `{username, password}` |
| `allowed_origin` | str(255) | `scheme://host:port`，凭据只会附在发往这个源的请求上 |
| `created_by`、`version`、`created_at`、`updated_at` | — | — |

唯一约束 `(agent_id, name)`。

### 2.5 `egress_rule`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str(64) | 主键，`egr_…` |
| `scheme` | str(8) | 默认 `https`；`http` 只用于内网放行网段里的目标（见 5.2） |
| `host` | str(253) | 小写，国际化域名转成 punycode。可以是精确主机，也可以是 `*.example.com`：只匹配一级子域，不匹配 `example.com` 本身 |
| `port` | int | 默认按协议取 443 或 80。要在 `TOOLHUB_ALLOWED_PORTS` 里，否则规则永远匹配不上（5.2 先拒绝），录入时报 400；端口没变的修改不查，配置收紧以后还能改备注、启停 |
| `path_prefix` | str(255) | 默认 `/`，必须以 `/` 开头 |
| `enabled` | bool | — |
| `note` | str(200) | 可空 |
| `created_by`、`version`、`created_at`、`updated_at` | — | — |

唯一约束 `(scheme, host, port, path_prefix)`。

### 2.6 加密的附加数据

`EnvelopeCipher.encrypt(..., aad=…)` 的 AAD 带表名、列和行 id，密文挪到别的行就解不开：

| 列 | AAD |
| --- | --- |
| `installed_tool.server_url_enc` | `installed_tool_url:{id}` |
| `installed_tool.secret_enc` | `installed_tool_secret:{id}` |
| `tool_binding.secret_enc` | `tool_binding_secret:{id}` |
| `http_credential.secret_enc` | `http_credential:{id}` |

### 2.7 能不能调用

一个操作能被某个绑定调用，要同时满足：

1. 工具 `status = enabled`；
2. 操作 `review_status = approved` 且 `enabled`；
3. 操作在这个绑定的 `tool_binding_operation` 里；
4. 工具是 `per_binding` 时，绑定有自带凭据；
5. 函数工具发布过；
6. 函数工具必填的配置都有值，`per_binding` 的配在绑定上（executor-v1.md 10.4）。

发布人对工具有没有 `use`，由 `check_bindings` 另外查（8.3）。

## 3 注册与同步远程 MCP 服务

### 3.1 地址校验

注册、修改地址、每次连接都校验一次，规则见 5.2。另外：

- 地址里可以有查询串，但整条地址按密钥加密保存，日志里只出现 `server_origin`。
- 同一个 `server_origin` 可以注册多次，比如同一个服务用不同的账号。

### 3.2 认证

| `auth_kind` | 保存什么 | 怎么发 |
| --- | --- | --- |
| `none` | — | — |
| `bearer` | 令牌 | `Authorization: Bearer <令牌>` |
| `headers` | 1–5 个请求头：名字存在工具上（`auth_header_names`），值加密 | 原样发送 |

- 工具是 `per_binding` 时，认证方式和请求头名仍由工具定，各绑定只填自己的令牌或请求头的值。
- 令牌和请求头的值都不超过 4096 个字符，不能有 CR、LF、NUL。
- 请求头名要符合 RFC 9110 的 token 语法，而且不能是这些：`Host`、`Content-Length`、`Transfer-Encoding`、`Connection`、`Upgrade`、`Proxy-*`、`Mcp-*`、`MCP-Protocol-Version`。
- 平台不会把用户的登录会话、平台签发的任何令牌转给 MCP 服务。规范明令禁止令牌透传。
- OAuth 不做，见 15.1。

### 3.3 连接测试与注册

```mermaid
sequenceDiagram
  participant W as 后台
  participant A as api
  participant S as MCP 服务
  W->>A: POST /tools/test-connection（地址、认证）
  A->>S: server/discover 或 initialize，再 tools/list
  A-->>W: 协议版本、服务信息、操作预览
  Note over W: 管理员逐个看操作：启用、标记副作用
  W->>A: POST /tools（地址、认证、各操作的 definition_hash 和选择）
  A->>S: 再取一次 tools/list
  A-->>W: 201 工具
```

- 连接测试不落库，整体超时 15 秒。返回的操作预览是：
  - 每个操作的 `name`、`title`、`description`、`input_schema`、`output_schema`、`annotations`；
  - `definition_hash`、初始的 `side_effect`、`warnings`。
- 注册时服务端重新取一次列表，避免测试和注册之间服务偷偷换了定义：
  - 哈希和请求里一致的操作，按管理员的选择直接设为 `approved`，`approved_by` 记注册人；
  - 测试之后才出现或变了的操作，记为 `pending`。
- 注册时取不到列表，返回 502 `MCP_CONNECT_FAILED`，什么都不保存。
- 注册在同一个事务里：
  - 写工具和操作；
  - 插入默认授权：全员「使用」；
  - 写审计；
  - 定好第一次定时同步的时间。

### 3.4 同步操作列表

**触发**：

- 定时：beat 每 5 分钟跑一次 `app.toolhub.tasks.sync_due_tools`，用 `FOR UPDATE SKIP LOCKED` 取到期的工具。
- 手动：`POST /tools/{id}/sync`。
- 调用时发现定义可能变了：服务说工具不存在、参数不合法，或者连续两次 `HeaderMismatch`。这时异步排一次同步，同一个工具 5 分钟内最多一次。
- 不订阅 `subscriptions/listen`（v1 不维持长连接），只靠定时同步。

**间隔**：

- 正常时，下次同步在 `ttlMs` 之后，夹在 30 分钟到 24 小时之间；服务没给 `ttlMs` 时 1 小时。都加 ±10% 的随机抖动。
- 规范说 `ttlMs` 是新鲜度提示，不是轮询间隔；主动轮询要加抖动和退避。这里轮询是为了发现定义被改，所以照做。
- 失败时间隔翻倍，最长 24 小时。

**取列表**：

- 用 `list_tools(cache_mode="bypass")` 分页取到底，最多 200 个操作。超出的不取，在工具上记一条警告。
- 用工具级凭据取。规范允许服务按请求的凭据返回不同的列表，`per_binding` 的绑定看到的可能更少，调到看不到的操作时按 `TOOL_FAILED` 返回（4.5）。
- 下列定义不入库，在工具上记警告：
  - 名字不匹配 2.2 的规则；
  - `inputSchema` 的根不是 object；
  - 输入或输出 schema 超过 64 KiB，或嵌套超过 32 层；
  - `x-mcp-header` 不合法。规范要求客户端把这种工具从列表里剔除；SDK 没剔除的，`discovery.py` 自己剔除。
- 描述超过 8000 个字符时截断保存，并在操作上记一条警告。

**比对**：

- 新出现的操作：插入，`enabled = true`，副作用按 3.6 给初始值。
- 列表里有的操作：更新 `current_*` 和 `last_seen_at`，再按下表重算状态。
- 列表里没有的操作：`removed`，不能调用。

| 条件 | `review_status` |
| --- | --- |
| `current_hash` 等于 `approved_hash` | `approved`。定义改回复核过的样子，或者消失后原样回来，都直接恢复 |
| 从没复核过（`approved_hash` 为空） | `pending` |
| 其余 | `changed`，复核前不能调用 |

整次比对在一个事务里。有变化时：

- 写 outbox `toolhub.operations.changed`；
- 写一条系统审计 `toolhub.tool.sync`，记新增、变更、移除的数量。

取不到列表时：

- `sync_status = failed`，操作的状态不动；
- 调用照常尝试，出错按 4.5 处理。

### 3.5 复核

- 状态是 `pending` 或 `changed`、而且启用着的操作，在工具详情里标为「待复核」。打开后能看到：
  - 当前定义的全文；
  - 对 `changed` 的操作，再看它和已复核定义的差异：描述逐行比较，schema 按 JSON 比较。
- `POST /tools/{id}/operations/{name}/approve`，请求体 `{definition_hash, side_effect, enabled}`：
  - `definition_hash` 必须等于当前的 `current_hash`，否则返回 409 `OPERATION_CHANGED`：管理员看到的不是最新的定义。
  - 通过后，`approved_definition` 换成当前定义，状态改成 `approved`，审计里记新旧哈希和副作用标记。
- 没有「驳回」：不复核就一直不能调用。不想用的操作，复核时把 `enabled` 设为 false，它就不再出现在待复核里，模型也看不到它。

### 3.6 副作用

- 初始值取自 annotations，规范要求客户端把它当作不可信的提示：
  - `side_effect = not readOnlyHint`；
  - 规范里 `readOnlyHint` 默认 false，所以没写 annotations 的操作默认有副作用。
  - `destructiveHint`、`idempotentHint`、`openWorldHint` 只在复核界面上作参考。
- 管理员随时可以改（`PATCH /tools/{id}/operations/{name}`）：
  - 改了以后 `side_effect_source = admin`，并记审计；
  - 从「有」改成「没有」，界面要先确认（12.4）。
- 有副作用的操作：`requires_confirmation` 恒为真；工具节点和智能体节点调用前都会暂停，等用户确认（agent-v1.md 5.3）。

### 3.7 描述可疑提示

同步时扫描操作的标题、描述和各参数的描述，命中下列特征就在 `warnings` 里记 `suspicious_text`，附上命中的片段：

- `<IMPORTANT>` 这类强调标签；
- 「忽略之前的指令」「不要告诉用户」等字样，中英文都查；
- 提到别的操作名、别的工具名；
- 敏感路径（`~/.ssh`、`id_rsa`、`.env`）；
- 网址、邮箱；
- 超长的 Base64 样式文本；
- 零宽字符和双向控制字符。

提示不阻止复核，只是在复核界面上标出「描述可疑」。交给模型的描述会先去掉零宽字符和双向控制字符，原文留在 `current_definition` 里供复核。

## 4 MCP 客户端

### 4.1 SDK 与连接方式

- 依赖：`mcp>=2.4,<3`（backend 已依赖 `mcp`，锁的是 2.4.0）。
- 每次调用通过 `mcp.Client` 完成，参数如下：

  | 参数 | 取值 |
  | --- | --- |
  | 传输 | `streamable_http_client(url, http_client=…, max_sse_event_size=4 MiB)` |
  | `mode` | 见 4.2 |
  | `read_timeout_seconds` | 见 4.3 |
  | `validate_tool_results` | `False`，结构化结果由平台自己校验（4.4）。SDK 用服务给的 schema 校验，schema 里的正则可能被构造成回溯爆炸 |
  | `client_info` | `agent-platform` 加平台版本 |

- 不传采样、信息征询（elicitation）、根目录的回调，也就不声明这些能力。服务要求额外输入（`input_required`）时，按失败处理（4.5）。
- httpx2 客户端由 `app/toolhub/mcp/transport.py` 构造：

  | 设置 | 取值 |
  | --- | --- |
  | `proxy` | `EGRESS_PROXY_URL` |
  | `trust_env` | `False` |
  | 超时 | 连接 5 秒，写 10 秒，连接池 5 秒；读超时按每次调用设置 |
  | `verify` | 系统信任库；配置了 `TOOLHUB_CA_BUNDLE` 时加载这个私有 CA |
  | 请求头 | 认证用的请求头（3.2） |
  | 传输 | 外面包一层，给响应体计数，单个响应超过 8 MiB 就中断。SDK 只限 SSE 的单个事件（`max_sse_event_size`），JSON 响应不限 |

- 只有开发环境允许不配代理：
  - 这时直连，并且钉住校验过的 IP；
  - 做法和 `app/core/http_safety.py` 的 `PinnedIPNetworkBackend` 一样，换成 httpcore2 的 `AsyncNetworkBackend`；
  - 两份实现共用同一组测试用例。
- 重定向：SDK 2.2 起只在服务地址的源内跟随重定向，其余不跟随，按错误返回。平台不再放宽。
- 日志：`app/core/logging.py` 的降噪列表里已有 `httpx`、`httpcore`，再加上 `httpx2`、`httpcore2`、`mcp`。httpx2 在 INFO 级别会记完整的请求地址，SDK 在 DEBUG 级别会记服务地址，地址里可能有密钥。

### 4.2 连接池与协议版本

- 每个进程一个连接池，键是 `(tool_id, 凭据指纹, tool.version)`：
  - 凭据指纹是解密后的凭据加上绑定 id 的 SHA-256；
  - 改了工具的配置，`version` 变了，旧连接自然不再被用到。
- 最多 200 个连接，空闲 5 分钟关闭，超出按最近最少使用淘汰。连接在 api 和 worker 进程里都可以用。
- `mode` 按工具上存的 `protocol_version` 选：
  - `2026-07-28` 时直接钉这个版本，把 `server_discovery` 作为 `prior_discover` 传入，省掉每次的探测；
  - 更早的版本用 `"legacy"`；
  - 还不知道时用 `"auto"`。
- 旧版服务有会话，SDK 自己维护 `Mcp-Session-Id`。收到 `SessionNotFoundError` 时，丢掉这个连接、重建，再试一次：这时请求还没被执行，重试是安全的。
- 连接里缓存着工具列表，`x-mcp-header` 镜像要用它：
  - 收到 `HeaderMismatch` 时，SDK 重新取列表后重发一次；
  - 第二次还不行，返回 `TOOL_FAILED`，并排一次同步。

### 4.3 超时、取消、并发与重试

| 项 | 做法 |
| --- | --- |
| 超时 | 取以下几项中最小的：工具节点的 `timeout_ms`（没填就不算这一项）、工具的 `timeout_ms`、`ctx.deadline` 的剩余时间。工具的上限在发布后调低了，也照样生效。设成 `read_timeout_seconds`，外面再套一层多 1 秒的 `asyncio.timeout` |
| 取消 | runtime 取消协程，SDK 就关掉这次请求的连接。对 2026-07-28 的服务，关连接本身就是取消信号。副作用可能已经发生，由 runtime 在执行详情里记为取消 |
| 并发 | 每个工具每个进程一个 `asyncio.Semaphore(max_concurrency)`，最多等 5 秒，等不到返回 `TOOL_FAILED`（并发已满） |
| 限流 | 用 core 的 `TokenBucketLimiter`：<br>- 工具一个桶 `toolhub:tool:{id}`，容量是 `rate_limit_per_minute`，每秒补 `rate_limit_per_minute / 60` 个；<br>- 绑定设了限流时再加一个桶 `toolhub:binding:{id}`。<br>令牌不够时：要等的时间不超过 1 秒就等一次，否则返回 `TOOL_FAILED`（限流） |
| 熔断 | 用 core 的 `CircuitBreaker`，每个工具每个进程一个。连续 5 次连接失败、5xx 或超时后断开 30 秒，期间直接返回 `TOOL_FAILED`（暂时不可用） |
| 重试 | 只要 `tools/call` 可能已经到了服务端，toolhub 就不重发。只有两种例外：<br>- 旧版服务的会话失效（4.2）；<br>- 请求发出之前连接就失败了（DNS 失败、连不上），而且操作没有副作用：重试一次。<br>节点级的重试归错误策略管（agent-v1.md 2.8），沿用同一个幂等键 |
| 幂等键 | 放进请求的 `_meta["agent-platform/idempotency-key"]`。这不是 MCP 标准字段，服务可以不理 |

### 4.4 调用结果的处理

`content` 拼成 `ToolCallResult.text`：

| 内容类型 | 处理 |
| --- | --- |
| text | 原样，多段之间空一行 |
| image、audio | 不交给模型，换成占位，如 `[图片 image/png 12 KB]` |
| resource_link | 换成 `[资源 名称 URI]`，不去取 |
| resource（内嵌） | 有 text 的取 text，前面加一行 URI；只有 blob 的换成占位 |

`structuredContent` 放进 `ToolCallResult.data`：

- 操作声明了 `outputSchema` 时先校验，不合法按失败处理（4.5）。
- 根是对象的原样放入；根不是对象的（数组、字符串等）包成 `{"value": …}`，`OperationDescriptor.output_schema` 也照样包一层。这样工具节点的输出里多一个 `value`。
- 没声明 `outputSchema` 也给了 `structuredContent` 的，不校验，照上一条放入。

**schema 校验**：

- 用 `jsonschema` 的 Draft 2020-12 校验器，入参和结构化结果都用它。
- 只解析本文档内的 `$ref`，不联网去取。
- 忽略 `pattern`、`patternProperties`、`format`：服务给的正则可能被构造成回溯爆炸。规范要求服务端自己校验输入，平台这一层只为尽早给模型反馈结构上的错误：类型、必填、枚举。

**上限与脱敏**：

- `text` 最多 100000 个字符，`data` 序列化后最多 1 MiB。超出的截断 `text`、丢掉 `data`，并标记 `truncated = true`。
- 单个响应体不超过 8 MiB，SSE 的单个事件不超过 4 MiB（4.1）。
- 这次调用用到的密钥（解密后的凭据、地址里的密钥段），在 `text`、`data`、错误信息里都换成 `***REDACTED***`。用 core 的 `redact_text`、`redact_value`。
- 「工具返回的数据」标记和进上下文前的截断由 runtime 做（agent-v1.md 第 7 节），toolhub 不加。

### 4.5 错误映射

`ToolCallResult.error_code` 只取下表这几种，runtime 再映射成节点和运行的错误码。

| 情况 | `status` | `error_code` |
| --- | --- | --- |
| 参数不符合 `inputSchema`（平台校验） | failed | `TOOL_ARGUMENTS_INVALID` |
| 现在的定义要用户确认，`ctx.confirmed` 为假 | failed | `CONFIRMATION_REQUIRED`，没有执行 |
| 工具停用，操作待复核或被管理员停用，`per_binding` 的绑定没有凭据 | failed | `TOOL_UNAVAILABLE` |
| 绑定不存在或不属于这个智能体，操作不在绑定里或已从服务上消失，工具已吊销 | failed | `REPUBLISH_REQUIRED` |
| 地址不在允许范围、解析到受限 IP、代理拒绝 | failed | `HTTP_TARGET_NOT_ALLOWED` |
| `isError: true` | failed | `TOOL_FAILED`，`text` 是服务给的错误说明，智能体节点把它交回模型自行纠正 |
| JSON-RPC 错误：未知工具、参数错误（-32602），或连续两次 `HeaderMismatch` | failed | `TOOL_FAILED`，并排一次同步 |
| 服务要求额外输入（`input_required`） | failed | `TOOL_FAILED`（工具需要额外输入，平台不支持） |
| 结构化结果不符合 `outputSchema`，或响应格式不对（`pydantic.ValidationError`） | failed | `TOOL_FAILED` |
| 认证失败（401、403） | failed | `TOOL_FAILED`（认证失败），同时写进工具的 `last_call_error` |
| 连接失败、TLS 失败、5xx、熔断、限流、并发已满 | failed | `TOOL_FAILED` |
| 响应体超过 8 MiB，或 SSE 单个事件超过 4 MiB | failed | `TOOL_FAILED`（响应过大） |
| 超时（`MCPError` 的 `REQUEST_TIMEOUT`，或外层 `asyncio.timeout`） | timeout | `TOOL_TIMEOUT` |
| 结果超长 | succeeded | —，`truncated = true` |

所有失败都在工具上更新 `last_call_error` 和 `last_call_error_at`，写库前先脱敏。同一工具 1 分钟内最多写一次，用 Redis 键去重。`CONFIRMATION_REQUIRED` 除外：操作没有被调用，只记指标，不计熔断、不扣限流、不记审计。

## 5 出口

### 5.1 出口代理

- 选 [Smokescreen](https://github.com/stripe/smokescreen)，MIT 许可，Stripe 出品。MCP 规范的安全实践里点名推荐它：
  - 它是 HTTP CONNECT 代理，建连时自己解析域名，拒绝内网地址；
  - 支持按网段、地址放行或拒绝（地址可以带端口），也支持按客户端角色配域名名单。
- 部署在执行区，即架构文档第 6 节和 14.1 的「出口代理」。toolhub 的流量都经 `EGRESS_PROXY_URL`，不允许直连。
- 平台流量走默认策略：
  - 拒绝的网段沿用 `deploy/egress/whitelist.conf` 的 `DENY_CIDR`；
  - `TOOLHUB_PRIVATE_CIDRS` 用 `--allow-range` 放行。
  - 端口和按域名的放行先在平台侧执行（5.2、5.3），代理侧以后再加（15.1）。
- 沙箱的流量不经这个代理：executor 另有沙箱出口代理，按每次执行登记的令牌放行域名，见 executor-v1.md 第 6 节。
- HTTPS 经 CONNECT 隧道，代理看不到路径和请求头，凭据不会落在代理日志里。明文 `http` 的目标（只限内网放行网段）按普通代理转发，代理看得到请求头，部署时关掉代理的请求头日志。
- 生产和预发：`EGRESS_PROXY_URL` 必填，启动时校验。知识库的网页抓取已经在用这个设置，也会一并经代理。开发环境可以不配，按 4.1 直连。`deploy/compose/docker-compose.dev.yml` 加一个可选的 smokescreen 服务。

### 5.2 地址规则

MCP 服务地址和 HTTP 请求节点的地址用同一套规则，实现在 `app/toolhub/execution/egress.py`，底层调 core 的 `validate_and_resolve_outbound_url`：

| 项 | 规则 |
| --- | --- |
| 协议 | 只允许 `https`。目标的 IP 全部落在 `TOOLHUB_PRIVATE_CIDRS` 里时，才允许 `http` |
| 端口 | 在 `TOOLHUB_ALLOWED_PORTS` 里，默认只有 443 |
| 主机 | 不能带用户名和密码，不能带片段；转小写，国际化域名转 punycode |
| 解析出的 IP | 每个都过 `is_forbidden_ip(allow_private=True, allowed_cidrs=TOOLHUB_PRIVATE_CIDRS, require_explicit_cidr=True)`：环回、链路本地、云元数据永远拒绝，内网只放行配置的网段 |
| DNS 重绑定 | 走代理时由代理在建连时再校验一次；直连时钉住校验过的 IP |
| 重定向 | MCP 由 SDK 限定同源；HTTP 请求节点一律不跟随 |
| 解析缓存 | 同一个主机的校验结果缓存 60 秒，只用于提前报错；真正拦截靠代理 |

新增设置（`app/core/config_toolhub.py` 的 `ToolhubSettings`，`Settings` 继承它）：

| 设置 | 默认 | 说明 |
| --- | --- | --- |
| `TOOLHUB_PRIVATE_CIDRS` | 空 | 允许访问的内网网段，逗号分隔。校验规则同 `SELF_HOSTED_ALLOWED_CIDRS`：不能含环回、链路本地和保留网段 |
| `TOOLHUB_ALLOWED_PORTS` | `443` | 逗号分隔 |
| `TOOLHUB_CA_BUNDLE` | 空 | 内网服务用私有 CA 时的证书文件路径 |

### 5.3 HTTP 请求节点的白名单

规则存在 `egress_rule`，由持有 `tool.manage` 的人管理。一个地址要和某条启用的规则在下面每一项上都匹配：

| 项 | 匹配 |
| --- | --- |
| 协议 | 相等 |
| 主机 | 精确匹配（不区分大小写，按 punycode 比）；或者 `*.example.com` 匹配恰好一级子域 |
| 端口 | 相等 |
| 路径 | 规范化后以 `path_prefix` 开头，而且在段边界上：`/v1` 匹配 `/v1` 和 `/v1/…`，不匹配 `/v10` |

- 路径规范化：
  - 先把非保留字符的百分号编码解开，再按 RFC 3986 消掉 `.` 和 `..` 段；
  - 拒绝包含 `%2F`、`%5C`、反斜杠或空段（`//`）的路径。
- 通配符后面至少要有两级，`*.com` 不行。平台不内置公共后缀表，`*.co.uk` 这类写法挡不住，所以录入界面在通配符旁边直接列出它会匹配哪些主机。
- MCP 服务的地址不进白名单：注册本身就是管理员的放行。

### 5.4 HTTP 请求的执行

`http_request` 的步骤：

1. **地址**：把 `query` 编码后接在 `url` 已有的查询串后面，得到最终地址；按 5.3 匹配白名单，按 5.2 校验。不通过就返回 `HTTP_TARGET_NOT_ALLOWED`。
2. **凭据**：节点选了凭据时：
   - 凭据必须属于 `ctx.agent_id`，否则当作已删除，返回 `REPUBLISH_REQUIRED`；
   - 请求的源必须等于凭据的 `allowed_origin`，否则返回 `HTTP_TARGET_NOT_ALLOWED`。
   - 按 `kind` 加请求头：`Authorization: Bearer …`、`Authorization: Basic …`，或自定义头。
   - 搭建者自己写了同名的头时，以凭据为准。
3. **请求头**：
   - 名字要符合 RFC 9110 的 token 语法，而且不能是：`Host`、`Content-Length`、`Transfer-Encoding`、`Connection`、`Keep-Alive`、`Upgrade`、`TE`、`Trailer`、`Proxy-*`；
   - 值里不能有 CR、LF、NUL，每个不超过 8 KiB，最多 20 个；
   - 非 GET 请求如果没写 `Idempotency-Key`，自动加上 `ctx.idempotency_key`；
   - `User-Agent` 固定为 `agent-platform/<版本>`。
4. **请求体**：

   | `kind` | `Content-Type` |
   | --- | --- |
   | `json` | `application/json` |
   | `form` | `application/x-www-form-urlencoded` |
   | `text` | `text/plain; charset=utf-8` |

   请求体不超过 1 MiB。
5. **发送**：用 core 的 `send_with_safe_redirects` 发最终地址，设置如下：
   - 经代理，不跟随重定向；
   - `max_response_bytes` 为 1 MiB；
   - 超时取节点的 `timeout_ms` 和 `ctx.deadline` 剩余时间中较小的。

   core 要为此加一个 `follow_redirects=False` 的选项：现在 `max_redirects=0` 遇到 3xx 会抛异常，而节点要的是把 3xx 原样返回。
6. **响应**：
   - `headers`：名字转小写，去掉 `set-cookie`，多个值用 `, ` 合并；
   - `body`：按 `Content-Type` 的 charset 解码，没有时按 UTF-8，解码失败的字节替换掉。二进制类型（`image/*`、`audio/*`、`video/*`、`application/octet-stream`、`application/pdf`、`application/zip`）换成占位，如 `[二进制内容 12 KB]`；
   - `json`：`Content-Type` 是 `application/json` 或以 `+json` 结尾，而且根是对象时才解析；否则为 `null`（见 15.2）；
   - 响应超过 1 MiB 时返回失败 `HTTP_FAILED`，说明是「响应超过 1 MiB」；
   - `body`、`headers` 里出现凭据的值时脱敏。
7. **结果**：
   - 拿到响应就算成功，非 2xx 也一样，由下游按 `status_code` 判断（agent-v1.md 3.3）；
   - 连不上、TLS 失败返回 `HTTP_FAILED`；超时返回 `timeout`。

URL、查询串、表单和 JSON 请求体里的占位符怎么编码，由 runtime 渲染时决定，toolhub 只收渲染后的结果。建议见 15.2。toolhub 拿到最终地址后仍然按第 1 步完整校验，就算编码漏了，也出不了白名单。

## 6 凭据

| 凭据 | 存在哪 | 谁能改 | 发给谁 |
| --- | --- | --- | --- |
| 工具级 | `installed_tool.secret_enc` | 持有 `tool.manage` 的人 | 这个工具的服务地址。工具是 `per_binding` 时只用于同步和连接测试 |
| 绑定级 | `tool_binding.secret_enc` | 对智能体有 `edit` 的人 | 同上。工具是 `per_binding` 时，调用都用它 |
| HTTP 凭据 | `http_credential` | 对智能体有 `edit` 的人 | 只附在发往 `allowed_origin` 的请求上 |

- **只写不读**：接口只收明文，只返回 `*_hint`，没有「查看密钥」的接口。脱敏规则同 model_hub 的 `mask_secret_prefix`：前 5 位加后 3 位；不超过 8 位的只露前 2 位，不超过 3 位的全遮。
- **加密**：用 core 的 `EnvelopeCipher`，AAD 见 2.6。
- **更换**：
  - 新值加密后覆盖，旧值不留，审计只记脱敏提示的变化；
  - 改 HTTP 凭据的 `allowed_origin` 时必须同时填密钥，否则 400 `CREDENTIAL_SECRET_REQUIRED`：不然有编辑权的协作者不知道密钥，也能把别人建的密钥指到白名单里的另一个源；
  - 主密钥轮换时，按 `needs_rotation` 批量重加密，由本模块提供各表的重加密函数，任务入口随 core 的轮换方案统一安排。
- **解密**：只在调用前解密。连接池里的 httpx2 客户端带着认证请求头，所以明文在内存里最多留到连接被回收（空闲 5 分钟）。
- **不外流**：凭据不进日志、快照、`run_step`、事件、审计摘要和错误信息，`OperationDescriptor` 里也没有凭据字段。
- **为什么这样分**：
  - MCP 服务由管理员注册和复核，凭据跟着工具走，搭建者用不着、也看不到；
  - 每个团队各有自己账号的服务，设成 `per_binding`；
  - HTTP 请求节点由搭建者自己配，凭据跟着智能体走；
  - 凭据绑定目标源，搭建者改了地址也不能把密钥发到别处。

## 7 绑定

### 7.1 规则

**新建**：

- 要对智能体有 `edit`，对工具有 `use`。后者在服务层用 `authorize_resource` 查，请求体里的工具 ID 不能绕过。
- 工具要是启用状态，否则返回 409 `TOOL_DISABLED`。
- `enabled_operations` 至少一项，最多 50 项，每项都要可调用（2.7 的前两条）。
- 别名唯一；不填时按 7.2 生成。
- 工具是 `per_binding` 时，必须带凭据；是 `shared` 时，带了凭据返回 400 `CREDENTIAL_MODE_MISMATCH`。
- 一个智能体最多 20 个绑定。同一个工具可以绑多次，比如用不同的凭据，别名要不同。

**修改**：

- 加操作：要可调用。
- 减操作：当前线上版本的工具节点还在用时，返回 409 `TOOL_BINDING_IN_USE`。只被智能体节点整体使用的，照样允许：线上版本少了这个函数，不会多出权限。
- `require_confirmation`：改了马上影响后续调用。快照里记着发布时的确认策略，runtime 取两者中更严的那个，所以关掉它不会放松线上版本，要重新发布才生效。
- 凭据：可以更换，不能读取。
- 限流：可以改。

**删除**：当前线上版本还引用这个绑定时，返回 409 `TOOL_BINDING_IN_USE`。只有草稿引用的，照删，草稿校验会报 `TOOL_BINDING_NOT_FOUND`。

绑定本身不分版本，每次改动都写审计。

### 7.2 函数名

约定见 agent-v1.md 第 7 节：匹配 `^[a-zA-Z][a-zA-Z0-9_]{0,63}$`，同一个智能体内唯一。生成规则：

1. **别名**：
   - 不填时取工具名里的 ASCII 字母和数字，转小写，各段用 `_` 连接，截到 16 位，再去掉末尾的 `_`，必须以字母开头：以数字开头时去掉开头的数字和 `_`（`2fa-helper` → `fa_helper`）；
   - 取不出来时（比如中文名），用 `tool` 加这个智能体里最小的未用序号：`tool1`、`tool2`……
   - 不填时取出的别名已被这个智能体占用，加最小的未用序号（`crm` → `crm2`），仍截到 16 位；搭建者自己填的重复时 409 `BINDING_ALIAS_DUPLICATE`。
2. **操作部分**：把操作名里 `[A-Za-z0-9_]` 以外的字符换成 `_`，连续的 `_` 合成一个，去掉首尾的 `_`；结果为空时用 `op`。
3. **拼接**：`function_name = 别名 + "__" + 操作部分`，超过 64 位时截断操作部分。
4. **冲突**：和这个智能体里已有的函数名冲突时，截到 57 位，再接 `_` 加上 SHA-256（`binding_id + "\n" + 操作名`）的前 6 位十六进制；还冲突时依次取后面的 6 位。原来写的「末尾 7 位换掉」会把短名字的操作名截掉，名字正好 64 位时两种写法一样。同一次修改里去掉的函数名，不分给这次新加的操作。

- 函数名在操作被启用到绑定上时生成，存进 `tool_binding_operation`，之后不再重算。
- 名字稳定，多轮对话的历史里引用的函数名才不会失效。

### 7.3 线上版本的引用

toolhub 不依赖 agent，「绑定或 HTTP 凭据还在被线上版本使用」由 agent 告诉 toolhub。写法照 model_hub 的引用登记（`app/model_hub/admin/references.py`），接口放在 `app/toolhub/references.py`，经 `app/toolhub/service.py` 导出：

```python
@dataclass(frozen=True, slots=True)
class ToolhubReference:
    kind: Literal["binding", "http_credential"]
    target_id: str                       # binding_id 或 credential_id
    agent_id: str
    agent_name: str
    agent_version_id: str
    version: int
    operations: tuple[str, ...] | None   # 工具节点用到的操作；None 表示智能体节点整体使用


class ToolhubReferenceSource(Protocol):
    async def find_references(
        self,
        session: AsyncSession,
        *,
        binding_ids: Sequence[str] = (),
        credential_ids: Sequence[str] = (),
    ) -> list[ToolhubReference]: ...


class ToolhubReferenceRegistry:
    def register(self, source: ToolhubReferenceSource) -> None: ...
    async def find_all(self, session: AsyncSession, **query: Sequence[str]) -> list[ToolhubReference]: ...
```

- agent 模块在 `app/agent/binding_refs.py` 实现引用源（agent-v1.md 10.1，归 R4），在 `create_app` 里登记到 `application.state.toolhub_references`。
- 只查各智能体的当前版本：
  - 绑定 ID 取快照的 `resources.bindings`；
  - 工具节点用到的操作，取快照图里工具节点的配置；
  - HTTP 凭据取快照的 `resources.http_credentials`。
- 查询为空时不查库；一类引用一条查询（如 `snapshot -> 'resources' -> 'bindings' ?| :ids`），不在循环里查库。
- 用到它的地方：
  - 删除绑定、从绑定里去掉操作、删除 HTTP 凭据：被引用时返回 409，扩展成员 `references` 里列出智能体和版本；
  - 删除工具：工具的任一绑定被引用时返回 409；
  - 停用工具：不阻止，确认弹窗里显示会受影响的智能体数；
  - 工具详情的「引用」页签。

## 8 ToolhubService 的实现

### 8.1 构造

- `build_toolhub_service(deps: ToolhubDeps) -> ToolhubService` 由 `app/toolhub/service.py` 提供。依赖有：
  - 会话工厂、`EnvelopeCipher`；
  - Redis（限流器、去重键）；
  - 设置、遥测；
  - IAM 授权存储的工厂。
- api 在启动时构造，挂到 `app.state.toolhub_service`；worker 在进程级运行时里构造一份。
- runtime 调用时不在请求事务里，所以每个方法自己开一个只读的短会话。后台接口用请求的会话，不经这个对象。

### 8.2 `describe_bindings(agent_id, binding_ids)`

- 返回 `{binding_id: (OperationDescriptor, …)}`。不属于 `agent_id` 的绑定不出现在结果里，调用方当作不存在。
- 只返回可调用的操作（2.7）。待复核、已移除、已停用的都不在里面。
- 字段都取自 `approved_definition`：
  - `title`：依次取 `title`、`annotations.title`、`name`；
  - `description`：去掉零宽字符和双向控制字符，最多 8000 个字符；
  - `output_schema`：根不是对象的包一层（4.4）；
  - `requires_confirmation = side_effect or binding.require_confirmation`；
  - `timeout_ms`：工具的 `timeout_ms`，即单次调用的上限（4.3）。
- 两条查询：一条连接绑定和工具，一条连接绑定的操作和操作定义。

### 8.3 `check_bindings(agent_id, refs, principal)`

`refs` 里每一项按下表的顺序检查，命中第一条就记一个问题，不再往下查：

| 检查 | 问题码 |
| --- | --- |
| 绑定不存在，或不属于这个智能体 | `TOOL_BINDING_NOT_FOUND` |
| 工具已吊销 | `TOOL_REVOKED` |
| 工具已停用 | `TOOL_DISABLED` |
| `principal` 对工具没有 `use`，用 `batch_allowed_actions` 一次查完 | `TOOL_NOT_USABLE` |
| 工具是 `per_binding`，绑定没有凭据 | `CREDENTIAL_NOT_FOUND` |
| 给了 `operation`：它不在绑定里 | `TOOL_OPERATION_NOT_FOUND` |
| 给了 `operation`：已从服务上消失（`review_status = removed`） | `TOOL_OPERATION_REMOVED` |
| 给了 `operation`：待复核 | `TOOL_OPERATION_PENDING_REVIEW` |
| 给了 `operation`：被管理员停用 | `TOOL_DISABLED` |
| 没给 `operation`（智能体节点整体检查）：绑定里一个可调用的操作都没有 | `TOOL_OPERATION_NOT_FOUND` |

发布时 `principal` 是发布人，调试运行时是调试人（agent-v1.md 13.3）；运行时复查也查发布人的权限，由 runtime 构造发布人的 `Principal`（13.4）。工具节点的必填参数检查（`TOOL_ARGUMENT_MISSING`）由 agent 用 `describe_bindings` 返回的 `input_schema` 做。

运行时复查对智能体节点按 `(binding_id, operation)` 逐个查快照里记的操作：`TOOL_OPERATION_NOT_FOUND` 表示搭建者已经从绑定里去掉，不算失败，其余问题让整次运行失败（agent-v1.md 13.4）。

### 8.4 `call_operation(binding_id, operation, arguments, ctx)`

1. **取数**：
   - 一条连接查询取齐绑定、工具、操作，确认绑定属于 `ctx.agent_id`，而且操作可调用（2.7）；
   - 不缓存：停用、复核状态的变化，下一次调用就生效。
2. **校验参数**：按 4.4 的校验器校验 `arguments`。不合法返回 `TOOL_ARGUMENTS_INVALID`，说明里列出前 5 条错误，供模型修正。
3. **确认**：现在的定义要用户确认、`ctx.confirmed` 为假的，返回 `CONFIRMATION_REQUIRED`，不往下走。
4. **限流、并发、熔断**：按 4.3。
5. **凭据**：解密工具级或绑定级凭据，组成认证请求头，算凭据指纹。
6. **校验地址**：校验服务地址（5.2，有缓存）。
7. **调用**：从连接池取客户端（4.2），调 `call_tool(operation, arguments, read_timeout_seconds=…, meta=…)`。
8. **处理结果**：按 4.4，脱敏。
9. **审计**：操作有副作用时，用 `record_detached` 记一条 `toolhub.operation.call`，成功和失败都记（第 10 节）。
10. **指标**：记调用指标（第 10 节）。

整个过程不抛业务异常，结果都放在 `ToolCallResult` 里返回。只有程序错误才抛出去，由 runtime 记成 `INTERNAL_ERROR`。

### 8.5 `check_http_target(url, *, agent_id, credential_id)`

- `url` 是 HTTP 请求节点的地址模板原样，toolhub 只看第一个 `{{#` 之前写死的部分。按 agent-v1.md 3.3，写死的部分至少含协议、主机和端口。
  - 调用方不自己截：只拿到截出来的前缀，分不清「后面还接着占位符」和「整个地址就到这里」（M2.3 实现时改，见 16.4）。
- 返回 `None` 表示允许，否则返回问题码。
- 检查项：
  - 协议和端口合规（5.2）；
  - 有一条启用的规则（5.3），协议、主机、端口都对得上；
  - 规则有 `path_prefix` 时，先看路径是不是完整的：
    - 没有占位符，或写死的部分已经到了查询串（含 `?`）：路径是完整的，按 5.3 照常匹配，`https://h/v1` 配规则 `/v1` 可以；
    - 否则写死的路径必须已经覆盖规则的前缀，而且停在段边界上。比如规则是 `/v1`：`https://h/{{#…#}}` 不行；`https://h/v1{{#…#}}` 也不行，渲染后可能是 `/v10`；`https://h/v1/{{#…#}}` 可以。
- 发布时不解析域名：域名指向会变，解析在每次请求时做。
- 给了 `credential_id` 时再查凭据：不存在或不属于 `agent_id` 返回 `CREDENTIAL_NOT_FOUND`；凭据的 `allowed_origin` 和地址的源不一致返回 `CREDENTIAL_ORIGIN_MISMATCH`（15.2 第 5 条，已采纳）。

### 8.6 `http_request(call, ctx)`

```python
@dataclass(frozen=True, slots=True)
class HttpCall:
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: str                                  # 渲染后的地址；模板里写的查询串已编码，留在这里
    query: tuple[tuple[str, str], ...]        # 节点 query 字段的名值对，未编码，可以同名；toolhub 编码后追加
    headers: tuple[tuple[str, str], ...]      # 渲染后的值
    body: bytes | None                        # 渲染并编码后的请求体
    body_kind: Literal["none", "json", "form", "text"]
    credential_id: str | None
    timeout_ms: int                           # 节点配置，默认 10000，上限 60000


@dataclass(frozen=True, slots=True)
class HttpCallResult:
    status: Literal["succeeded", "failed", "timeout"]   # 拿到响应就是 succeeded，含非 2xx
    status_code: int | None
    headers: Mapping[str, str]                # 小写名，去掉 set-cookie，多个值用 ", " 合并
    body: str                                 # 解码后的文本；二进制换成占位
    json: Mapping[str, Any] | None            # 根是对象的 JSON 才有
    error_code: str | None                    # HTTP_FAILED、HTTP_TARGET_NOT_ALLOWED、REPUBLISH_REQUIRED
    error_message: str | None
    elapsed_ms: int
```

步骤见 5.4。节点的四个输出 `status_code`、`headers`、`body`、`json` 由 runtime 从这里取。

## 9 IAM 与接口

### 9.1 工具的解析器

`app/toolhub/resources.py` 实现 `ResourceResolver`，在 `create_app` 里用 `register_toolhub_resources(registry)` 登记：

| 方法 | 行为 |
| --- | --- |
| `get_resource(id)` | 工具存在就返回 `ResourceRef(TOOL, id, owner_id=None, name)`。停用和吊销的也返回，管理员还要能管它的授权 |
| `transfer_owner` | 什么都不做，工具没有所有者 |
| `count_owned` | 返回 0 |
| `transfer_all_owned` | 返回空列表 |

- 授权：
  - 注册工具的同一个事务里，用 `GrantStore.upsert_resource_grant` 插入「全员、使用」；
  - 删除工具时，用 `delete_resource_grants(TOOL, id)` 删掉它的全部授权行。
- 授权的增删改沿用 IAM 现有接口 `/api/admin/v1/iam/resources/tool/{id}/grants`。持有 `tool.manage` 的人对所有工具都有 `grant`。
- 改了 IAM 的资源模块清单，要同步更新 `docs/design/iam-v1.md`。

### 9.2 接口清单

前缀都是 `/api/admin/v1`：

- 列表接口用游标分页，和知识库的一样；
- 修改接口带 `If-Match`，`ETag` 由行的 `version` 生成；
- 新建接口支持 `Idempotency-Key`；
- 每个路由都要用 `require_permission` 或 `require_resource` 守卫，`tests/security/test_iam_route_coverage.py` 会检查。

**工具**

| 方法与路径 | 权限 | 说明 |
| --- | --- | --- |
| `GET /tools` | `tool.read`；带 `action=use` 时只要求登录 | 查询参数：`q`（名称包含）、`status`、`type`、`action=use`（只列有使用权的，画布的选择器用；这时每项只有 `id、name、type、status、operation_count、my_actions`）。不带 `action=use` 时每项：`id、name、type、status、server_origin、auth_kind、auth_header_names、credential_mode、operation_count、pending_review_count、sync_status、last_synced_at、my_actions` |
| `POST /tools/test-connection` | `tool.manage` | `{server_url, auth}` → `{protocol_version, server_info, operations, warnings}`，不落库（3.3） |
| `POST /tools` | `tool.manage` | 注册：`{name, description, server_url, auth, credential_mode, timeout_ms, operations: [{name, definition_hash, enabled, side_effect}]}`，返回 201。`auth` 是 `{kind: "none"}`、`{kind: "bearer", token}` 或 `{kind: "headers", headers: [{name, value}]}` |
| `GET /tools/{id}` | `tool.read` | 详情。`auth` 只有 `{kind, header_names, hint}`；地址只给 `server_url_hint` |
| `PATCH /tools/{id}` | `tool.manage` | `name、description、credential_mode、timeout_ms、max_concurrency、rate_limit_per_minute`。改 `credential_mode` 都要在弹窗里先确认：<br>- 改成 `shared`：清掉各绑定自带的凭据；<br>- 改成 `per_binding`：已有的绑定补上凭据之前都不能调用，弹窗里显示受影响的智能体数 |
| `PUT /tools/{id}/connection` | `tool.manage` | 换地址或凭据：`{server_url?, auth?}`，都是只写。保存前先连一次，成功后立刻同步 |
| `POST /tools/{id}/enable`、`/disable` | `tool.manage` | 停用的响应里带受影响的智能体数 |
| `DELETE /tools/{id}` | `tool.manage` | 当前线上版本都没引用它的任何绑定时，连同绑定一起删；否则返回 409 `TOOL_IN_USE`，带 `references` |
| `POST /tools/{id}/sync` | `tool.manage` | 手动同步，返回 `{added, changed, removed}` |
| `GET /tools/{id}/operations` | `tool.read`，或对这个工具有 `use` | 可调用的操作：`{operation, title, description, input_schema, output_schema, side_effect}`（agent-v1.md 第 8 节），每项另带 `timeout_ms`（工具的上限，节点面板的超时控件用） |
| `GET /tools/{id}/catalog` | `tool.manage` | 全部操作，含待复核、已移除、已停用的，每项另带 `review_status、enabled、side_effect_source、warnings`。工具详情的「操作」页签用 |
| `GET /tools/{id}/operations/{name}` | `tool.manage` | 一个操作的当前定义和已复核定义，复核时对比用 |
| `PATCH /tools/{id}/operations/{name}` | `tool.manage` | `{enabled?, side_effect?}` |
| `POST /tools/{id}/operations/{name}/approve` | `tool.manage` | `{definition_hash, side_effect, enabled}`（3.5） |
| `GET /tools/{id}/references` | `tool.read` | 用到这个工具的智能体：名称、绑定别名、当前版本是否在用 |

**绑定**（路径和字段已在 agent-v1.md 第 8 节约定，这里补全）

| 方法与路径 | 权限 | 说明 |
| --- | --- | --- |
| `GET /agents/{id}/tool-bindings` | 智能体 `view` | 每项：`id、alias、tool: {id, name, status}、operations: [{operation, function_name, title, input_schema, output_schema, side_effect, requires_confirmation, available, timeout_ms}]、require_confirmation、credential: {configured, hint}、rate_limit_per_minute` |
| `POST /agents/{id}/tool-bindings` | 智能体 `edit`，加上对工具的 `use` | `{tool_id, alias?, enabled_operations, require_confirmation, config_override}` |
| `PATCH /agents/{id}/tool-bindings/{binding_id}` | 智能体 `edit` | 同上，字段都可选；`alias`、`tool_id` 不能改 |
| `DELETE /agents/{id}/tool-bindings/{binding_id}` | 智能体 `edit` | 被当前线上版本引用时返回 409 `TOOL_BINDING_IN_USE` |

- `available` 表示这个操作现在能不能调用，画布据此把不可用的标出来。
- MCP 工具的 `config_override` 只在工具是 `per_binding` 时填，按工具的 `auth_kind` 取一种写法：

  | `auth_kind` | `config_override` |
  | --- | --- |
  | `bearer` | `{"credential": {"token": "…"}}` |
  | `headers` | `{"credential": {"headers": {"X-Api-Key": "…"}}}`，请求头名和工具的 `auth_header_names` 一一对应 |

  凭据加密后存进 `secret_enc`，`config_override` 列仍是 `{}`；响应里只有 `credential: {configured, hint}`。
- 绑定上的 `require_confirmation` 只管没有副作用的操作：有副作用的操作不看它，一律要确认。界面在有副作用的操作行上标「需确认」，开关不必锁定。

**HTTP 请求节点**

| 方法与路径 | 权限 | 说明 |
| --- | --- | --- |
| `GET /agents/{id}/http-credentials` | 智能体 `view` | 每项：`id、name、kind、header_name、allowed_origin、hint、updated_at` |
| `POST /agents/{id}/http-credentials` | 智能体 `edit` | `{name, kind, header_name?, allowed_origin, secret}`。`secret` 按 `kind` 分：`{token}`、`{username, password}` 或 `{value}` |
| `PATCH /agents/{id}/http-credentials/{credential_id}` | 智能体 `edit` | `name`、`secret`（更换）、`allowed_origin` |
| `DELETE /agents/{id}/http-credentials/{credential_id}` | 智能体 `edit` | 被当前线上版本引用时返回 409 `CREDENTIAL_IN_USE` |
| `POST /agents/{id}/http-targets/check` | 智能体 `edit` | `{url, credential_id?}` → `{allowed, code}`。`url` 可以是写死的前缀，也可以是一个完整地址。按 8.5 查地址，给了凭据再查它属于这个智能体、源和地址一致。画布即时提示用 |

**白名单**

| 方法与路径 | 权限 | 说明 |
| --- | --- | --- |
| `GET /egress-rules` | `tool.read` | 全部规则，不分页，最多 500 条 |
| `POST /egress-rules` | `tool.manage` | `{scheme, host, port, path_prefix, note}` |
| `PATCH /egress-rules/{id}`、`DELETE /egress-rules/{id}` | `tool.manage` | — |

### 9.3 接口错误码

| HTTP | `code` | 什么时候 |
| --- | --- | --- |
| 404 | `TOOL_NOT_FOUND`、`TOOL_OPERATION_NOT_FOUND`、`TOOL_BINDING_NOT_FOUND`、`HTTP_CREDENTIAL_NOT_FOUND`、`EGRESS_RULE_NOT_FOUND` | 不存在 |
| 409 | `TOOL_NAME_DUPLICATE`、`BINDING_ALIAS_DUPLICATE`、`HTTP_CREDENTIAL_NAME_DUPLICATE`、`EGRESS_RULE_DUPLICATE` | 名字重复 |
| 409 | `TOOL_IN_USE`、`TOOL_BINDING_IN_USE`、`CREDENTIAL_IN_USE` | 被当前线上版本引用，扩展成员 `references` 列出智能体 |
| 409 | `OPERATION_CHANGED` | 复核时看到的定义已经不是最新的 |
| 409 | `TOOL_DISABLED` | 绑定到停用或吊销的工具 |
| 409 | `TOOL_BINDING_LIMIT`、`EGRESS_RULE_LIMIT` | 一个智能体的绑定数到了 20，白名单到了 500 条 |
| 412、428 | `ETAG_MISMATCH`、`PRECONDITION_REQUIRED` | core 已有 |
| 403 | `TOOL_NOT_USABLE` | 绑定时对工具没有使用权 |
| 400 | `TOOL_URL_NOT_ALLOWED` | 服务地址不符合 5.2 |
| 400 | `TOOL_OPERATION_NOT_CALLABLE` | 绑定时选了不可调用的操作 |
| 400 | `CREDENTIAL_MODE_MISMATCH` | 绑定的凭据和工具的 `credential_mode` 不符 |
| 400 | `CREDENTIAL_KIND_MISMATCH` | 凭据的写法和认证方式不符：绑定凭据按工具的 `auth_kind` 填（请求头名要和 `auth_header_names` 一一对应），更换 HTTP 凭据的密钥要和它的 `kind` 一致 |
| 400 | `CREDENTIAL_SECRET_REQUIRED` | 改 HTTP 凭据的 `allowed_origin` 时没有同时填密钥（第 6 节「更换」） |
| 400 | `HEADER_NOT_ALLOWED` | 认证请求头或凭据的请求头名不合规 |
| 400 | `EGRESS_RULE_INVALID` | 通配符太宽、路径前缀不合规、端口不在 `TOOLHUB_ALLOWED_PORTS` 里 |
| 502 | `MCP_CONNECT_FAILED` | 注册、换地址、手动同步时连不上，或返回的不是合法的 MCP 响应。`detail` 是脱敏后的原因 |
| 503 | `TOOLHUB_UNINITIALIZED` | 应用没装配加密器或 `ToolhubService`（不校验配置启动的测试应用） |

- 业务校验用 400，和 model_hub、iam 的 `bad_request` 一致；请求体本身不合法仍是 core 的 422。
- `409 … references` 和 agent-v1.md 9.1 的 `issues` 一样，靠 `AppError` 的 `extensions` 参数输出。

## 10 审计与计量

审计的 `category` 是 `toolhub`，动作按「模块.对象.动作」命名。`summary` 里不放密钥、令牌和完整地址，只放脱敏提示和 `server_origin`。

| 动作 | 什么时候 | `summary` |
| --- | --- | --- |
| `toolhub.tool.register` | 注册 | 名称、`server_origin`、认证方式、操作数、启用和标了副作用的操作、`default_grant`（同 agent-v1.md 18.3） |
| `toolhub.tool.update` | 改设置 | 改了哪些字段（旧值、新值） |
| `toolhub.tool.connection.update` | 换地址或凭据 | `server_origin` 新旧值、脱敏提示新旧值 |
| `toolhub.tool.enable`、`.disable`、`.delete` | 启停、删除 | 受影响的智能体数 |
| `toolhub.tool.sync` | 手动同步；定时同步发现变化时（操作人是系统） | 新增、变更、移除的数量和操作名 |
| `toolhub.operation.approve` | 复核通过 | 操作名、新旧哈希、副作用、是否启用 |
| `toolhub.operation.update` | 改副作用或启停 | 旧值、新值 |
| `toolhub.binding.create`、`.update`、`.delete` | 绑定变更 | 智能体、工具、别名、操作的增减、确认开关、凭据是否更换 |
| `toolhub.http_credential.create`、`.update`、`.delete` | HTTP 凭据变更 | 智能体、名称、`allowed_origin`、脱敏提示 |
| `toolhub.egress_rule.create`、`.update`、`.delete` | 白名单变更 | 规则内容 |
| `toolhub.operation.call` | 有副作用的操作被调用，成功和失败都记 | `run_id`、智能体、绑定、操作、结果、耗时、幂等键前 8 位、参数的键名（不记参数值） |

- 管理接口的成功写操作用 `AuditSink.record`，和业务在同一个事务里。
- 被拒、失败的写操作用 `record_detached` 或 `record_rejection`。
- 调用发生在运行时，不在请求事务里，一律用 `record_detached`。
- 鉴权失败由 IAM 的守卫记 `authz.denied`。

指标（`app/core/telemetry.py` 的注册表）：

| 指标 | 标签 | 说明 |
| --- | --- | --- |
| `ap_tool_executions_total`（已有） | `tool_type`、`status` | 每次调用加 1 |
| `ap_toolhub_call_duration_seconds` | `tool_id`、`status` | 调用耗时直方图 |
| `ap_toolhub_call_errors_total` | `tool_id`、`error_code` | 失败次数 |
| `ap_toolhub_sync_total` | `status` | 同步次数 |
| `ap_toolhub_operation_changes_total` | `tool_id`、`kind`（added、changed、removed） | 定义变化的次数，偷改描述在这里能看出来 |
| `ap_toolhub_egress_blocked_total` | `reason` | 被地址规则拦下的次数 |
| `ap_toolhub_http_requests_total` | `rule_id`、`status_class` | HTTP 请求节点的请求。用规则 id 作标签，不用主机名，防止标签数量失控 |
| `ap_toolhub_rate_limited_total` | `scope`（tool、binding） | 限流次数 |

v1 不做调用统计页面，工具详情只显示最近一次失败的原因（见 15.1）。

## 11 停用、移除与吊销

| 事件 | 草稿和发布校验 | 线上运行 | 怎么恢复 |
| --- | --- | --- | --- |
| 工具停用 | `TOOL_DISABLED` | `TOOL_UNAVAILABLE` | 管理员启用后马上恢复，不用重新发布 |
| 工具被吊销 | `TOOL_REVOKED` | `REPUBLISH_REQUIRED` | 管理员升级或切换到没被吊销的版本，再启用，不用重新发布；没有可用的版本时换用别的工具，重新发布 |
| 操作定义变了，待复核 | `TOOL_OPERATION_PENDING_REVIEW` | `TOOL_UNAVAILABLE` | 管理员复核通过后马上恢复 |
| 操作从服务上消失 | `TOOL_OPERATION_REMOVED` | `REPUBLISH_REQUIRED` | 服务恢复这个操作；智能体节点用到的，也可以从绑定里去掉它；工具节点用到的，改图后重新发布 |
| 操作被管理员停用 | `TOOL_DISABLED` | `TOOL_UNAVAILABLE` | 管理员启用 |
| 绑定被删 | `TOOL_BINDING_NOT_FOUND` | `REPUBLISH_REQUIRED` | 重新绑定，重新发布 |
| 发布人失去使用权 | `TOOL_NOT_USABLE` | `REPUBLISH_REQUIRED` | 恢复授权，或由有权限的人重新发布 |
| 自带凭据缺失 | `CREDENTIAL_NOT_FOUND` | `TOOL_UNAVAILABLE` | 补上凭据 |
| 必填配置没填 | `FUNCTION_CONFIG_MISSING`（后台编写的）、`PACKAGE_CONFIG_MISSING`（仓库装的） | `TOOL_UNAVAILABLE` | 补上配置 |
| 凭据失效（服务返回 401） | — | `TOOL_FAILED` | 更换凭据 |
| HTTP 凭据被删 | `CREDENTIAL_NOT_FOUND` | `REPUBLISH_REQUIRED` | 重新建凭据，重新发布 |

- 智能体节点（agent-v1.md 13.4）：
  - 快照记下发布时暴露的操作。运行时只用其中现在仍在绑定里的：搭建者从绑定里去掉的，模型看不到，不算失败（7.1）；
  - 剩下的有一个不可调用，整次运行就失败，符合架构文档 5.2「出错就拒绝，不降级」。
- 「停用」「待复核」「缺凭据」处理后马上恢复，报 `TOOL_UNAVAILABLE`；`REPUBLISH_REQUIRED` 只用于删除、移除、吊销和权限丢失。
- 每次变化都写 outbox，供 runtime 让复查缓存失效：

  | topic | payload |
  | --- | --- |
  | `toolhub.tool.changed` | `tool_id、status、version` |
  | `toolhub.operations.changed` | `tool_id、operations: [{name, review_status}]` |
  | `toolhub.binding.changed` | `binding_id、agent_id、deleted` |
  | `toolhub.http_credential.changed` | `credential_id、agent_id、deleted` |
  | `toolhub.egress_rule.changed` | `rule_id` |

- outbox 的投递现在还没有订阅方。runtime 的复查在 M2.1 不缓存（agent-v1.md 13.4），这些事件留给以后加缓存时让缓存失效。
- 仓库的吊销由 `app.toolhub.tasks.sync_store` 处理：当前版本被吊销时，把工具的 `status` 置为 `revoked`（store-v1.md 6.5）。

## 12 后台页面

页面遵守 AGENTS.md 的界面规范：

- 页头只有标题，计数只在分页条；
- 筛选不加标签，空态只写一句话；
- 风险提示放在确认弹窗里，或者紧贴按钮。

按钮按权限显示：用 `useCan` 或 `<Can>` 判断 `tool.manage`。

### 12.1 路由与菜单

| 路径 | 页面 | `meta.perm` |
| --- | --- | --- |
| `tools/list` | 工具列表 | `tool.read` |
| `tools/egress` | 出网白名单，修改要 `tool.manage` | `tool.read` |
| `tools/:toolId` | 工具详情，不进菜单；`meta` 带 `hidden: true`、`activeMenu` 指向工具列表，写法同 `knowledge/:kbId` | `tool.read` |

- 一级菜单是「工具」，前两个是它的子路由，写法同 `models`。
- 菜单图标的键是 `tools`，在 `router/menu.ts` 的 `MENU_ICONS` 里对应 Element Plus 的 `Tools`。

### 12.2 工具列表

- 页头「工具」，右侧「注册」按钮。
- 筛选：名称（占位文字「名称」）、状态（占位文字「状态」）。
- 表格列：
  - 名称；
  - 地址（只显示 `server_origin`）；
  - 状态；
  - 操作数；
  - 待复核：大于 0 时显示数字徽标；
  - 最近同步。

  状态用 `StatusTag` 显示：正常、已停用、已吊销、连接失败。「连接失败」指已启用但 `sync_status = failed`。
- 分页条显示「共 N 条」。
- 空态：「暂无工具」。有 `tool.manage` 的人另附「注册」按钮。

### 12.3 注册对话框

分两步，在同一个对话框里完成：

1. **连接**：
   - 填名称、说明、地址（占位文字「https://…/mcp」）；
   - 认证用单选：无、Bearer、请求头。请求头复用 `views/models/providers/HeaderListEditor.vue`，值用密码框；
   - 凭据范围：所有智能体共用、每个智能体自带；
   - 超时：数字框，单位「秒」，`min`、`max` 由控件限定。
   - 点「连接」调连接测试。
2. **操作**：
   - 列出全部操作：名称、标题、描述（默认折叠）、「启用」勾选、「有副作用」开关；
   - 命中可疑特征的操作标「描述可疑」；annotations 的提示以小标签放在开关旁边。
   - 点「注册」提交。
   - 有操作被设成没有副作用时，按钮旁就近提示：「调用这些操作前不再询问用户」。

连接失败时，错误显示在「连接」按钮下方，不弹窗。

### 12.4 工具详情

页头是工具名，右侧放「同步」「停用」或「启用」按钮。下面四个页签：

| 页签 | 内容 |
| --- | --- |
| 操作 | 数据来自 `GET /tools/{id}/catalog`。表格：名称、标题、状态（可用、待复核、已变更、已移除、已停用）、「有副作用」开关、「启用」开关；点一行打开抽屉，看完整定义。待复核的抽屉里有对比视图和「通过」按钮 |
| 设置 | 基本设置的表单；连接卡片显示地址和凭据的脱敏提示、最近同步、最近一次调用失败的时间和原因，带「更换」按钮，打开对话框重新填，保存前先连一次 |
| 授权 | 复用 `components/grant/ResourceGrantPanel.vue`，资源类型 `tool`，只有「使用」一级 |
| 引用 | 用到这个工具的智能体：名称、绑定别名、当前版本是否在用；名称链接到智能体页面 |

确认弹窗（用 `components/common/confirm.ts`）：

| 操作 | 弹窗内容 |
| --- | --- |
| 停用 | 「停用后，用到它的 N 个智能体运行时会失败」 |
| 删除 | 列出会一起删掉的绑定数 |
| 把副作用从「有」改成「没有」 | 「调用前不再询问用户」 |
| 复核通过 | 再展示一遍描述的差异 |

### 12.5 出网白名单

- 表格列：协议、主机、端口、路径前缀、备注、「启用」开关。
- 新增和编辑共用一个对话框，主机输入通配符时，就近列出会匹配哪些主机。
- 删除要确认：「用到这个地址的 HTTP 请求节点运行时会失败」。
- 空态：「暂无规则」。

### 12.6 前端文件归属

| 文件 | 内容 |
| --- | --- |
| `apps/admin/src/views/tools/ToolListView.vue`、`ToolDetailView.vue`、`EgressRulesView.vue` | 三个页面 |
| `views/tools/list/`：`ToolRegisterDialog.vue`、`ConnectionFields.vue`、`OperationPickTable.vue`、`useToolActions.ts`、`toolForm.ts` | 列表和注册 |
| `views/tools/detail/`：`OperationsTab.vue`、`OperationDrawer.vue`、`OperationDiff.vue`、`SettingsTab.vue`、`ConnectionDialog.vue`、`ReferencesTab.vue`、`useOperationActions.ts` | 详情 |
| `views/tools/egress/`：`EgressRuleDialog.vue`、`egressForm.ts` | 白名单 |
| `apps/admin/src/api/tools.ts` | 管理接口的封装：工具、目录、复核、白名单 |
| `apps/admin/locales/tools/zh-CN.yaml`、`en.yaml` | 文案，两种语言的键要一致。`errors:` 下放 9.3 的全部错误码，包括绑定和 HTTP 凭据接口的（admin-agent-v1.md 约定它们归这里） |
| `components/audit/catalog.ts`、`locales/audit/` | 加上第 10 节的审计动作，写法同知识库 |
| 各 `*.test.ts` | 组件和表单逻辑的测试，用 `src/testing` 的工具函数 |

- `router/routes.ts`、`router/menu.ts` 是共享文件，由主控合并。
- 智能体页面里的绑定、HTTP 凭据、目标检查的界面和 `api/toolBindings.ts` 归 admin-agent-v1.md，复用本文的接口；本文不建共享组件。

## 13 代码结构与分工

```
backend/app/toolhub/
  __init__.py
  enums.py             # ToolType、ToolSource、ToolStatus、AuthKind、CredentialMode、ReviewStatus、HttpCredentialKind
  tables.py            # 第 2 节的六张表
  errors.py            # 第 9.3 节的错误
  repo/                # 只本模块用，按组分文件（见下面的分组）
  service.py           # 对外门面：第 8 节的协议和数据类、ToolhubDeps、build_toolhub_service、
                       # install_toolhub_service
  resources.py         # IAM 解析器、默认授权
  references.py        # ToolhubReference、引用源协议与注册表（7.3）
  router.py            # 汇总下面的路由
  schemas/             # tools.py、operations.py、bindings.py、http_credentials.py、egress.py
  api/                 # deps.py（共用的依赖），tools.py、operations.py、bindings.py、
                       # http_credentials.py（含目标检查）、egress_rules.py
  admin/
    tools_service.py   # 注册、修改、换连接、启停、删除
    sync.py            # 取列表、规范化、算哈希、比对（3.4）
    review.py          # 复核、改副作用（3.5、3.6）
    bindings_service.py
    function_names.py  # 别名和函数名（7.2）
    http_credentials_service.py
    egress_service.py  # 白名单的增删改
  mcp/
    contracts.py       # McpEndpoint、McpToolCall、McpCallOutcome、McpCaller：execution 调 MCP 的接口
    transport.py       # httpx2 客户端：代理、超时、TLS、直连时钉住 IP
    client_pool.py     # 连接池与协议版本（4.2）
    discovery.py       # list_tools 分页、校验定义、去不可见字符
    results.py         # CallToolResult → ToolCallResult（4.4）
    errors.py          # 异常 → error_code（4.5）
    scanning.py        # 描述可疑提示（3.7）
  execution/
    service_impl.py    # ToolhubServiceImpl：第 8 节的五个方法
    calls.py           # call_operation
    http_calls.py      # http_request
    egress.py          # 地址规则与白名单匹配（5.2、5.3）
    limits.py          # 限流、并发、熔断
    schemas.py         # 去掉 pattern 的 schema 校验器
    secrets.py         # 加解密（AAD 见 2.6）、凭据转请求头、脱敏用的密钥列表和提示
  tasks.py             # sync_due_tools；sync_store、purge_skill_workspaces（M4）
  store_client/        # 仓库同步：TUF 客户端、目录、吊销（M4，store-v1.md 第 6 节）
  packages/            # 包规则、制品、运行环境、权限（M4，store-v1.md 第 3、7、9 节）
  skills/              # 技能的说明、文件、工作区（M4，store-v1.md 第 10 节）
```

文件不超过 500 行，函数不超过 60 行（代码形状检查）。按上面拆，一般不会超。

**分组**：按功能纵向分，每组从接口一直做到表的读写，只改自己的文件。共用的文件（`enums`、`tables`、`errors`、`schemas/common.py`、`api/deps.py`、`service.py`、`references.py`、`mcp/contracts.py`）归主控，要改时写进报告。

| 组 | 内容 | 文件 |
| --- | --- | --- |
| A 骨架（已完成） | 表、迁移 0011、错误、请求和响应的 schema、占位路由（501，实现后已删）、解析器和默认授权、设置；对外门面和组之间的接口 | 上面的共用文件，`resources.py`、`router.py`、`schemas/`、`api/` 的占位、`repo/__init__.py`、`execution/secrets.py`、`execution/egress.py` 的 `origin_of` |
| B1 MCP 客户端与工具 | 第 4 节；注册、连接测试、同步、修改、换连接、启停、删除、引用页签（3.1–3.4、3.7） | `mcp/*`（除 `contracts.py`）、`admin/tools_service.py`、`admin/sync.py`、`tasks.py`、`repo/tools.py`、`api/tools.py`、`schemas/tools.py` |
| B2 执行 | 第 5 节、第 8 节：`ToolhubService` 的实现、出口检查、限流、HTTP 请求 | `execution/*`（`secrets.py` 只加不改）、`repo/execution.py`，core 的 `send_with_safe_redirects` 加 `follow_redirects` |
| B3 复核与绑定 | 复核和改副作用（3.5、3.6）、绑定和函数名（7.2）、HTTP 凭据、出网白名单 | `admin/review.py`、`bindings_service.py`、`function_names.py`、`http_credentials_service.py`、`egress_service.py`，`repo/operations.py`、`bindings.py`、`egress.py`，`api/operations.py`、`bindings.py`、`http_credentials.py`、`egress_rules.py`，`schemas/` 里对应的文件 |
| B4 前端 | 第 12 节的页面 | 12.6 |
| C 集成 | 主控 | 见下 |

组之间的接口：

- execution 调 MCP 只经过 `McpCaller`：B1 的 `client_pool.shared_client_pool(settings)` 返回实现，`ToolhubServiceImpl` 没传 `caller` 时用它；B2 的测试注入假的 `McpCaller`。
- 地址检查只有一处：`execution/egress.py` 的 `check_target_url(url, settings) -> CheckedTarget`，注册、连接测试、同步、调用、HTTP 请求都用它。B2 实现之前，B1 的测试用 monkeypatch 放行环回地址。
- 读表各写各的：`repo/execution.py` 只读，给 `describe_bindings`、`check_bindings`、`call_operation` 用；`McpCallOutcome.resync` 为真时，B2 把这个工具的 `next_sync_at` 改成现在，由同步任务去重新取列表。
- `tool_operation` 有两组写：同步和注册写上游定义（B1，`repo/tools.py`），复核写复核过的定义和状态（B3，`repo/operations.py`）。复核带上看到的 `definition_hash`，同步在这之间改了定义时复核失败。
- 删除工具、删除绑定、停用操作前查引用，都经 `app.state.toolhub_references` 的 `find_all`；骨架里智能体的引用源还查不到引用，由 agent 那边的 R4b 补上（agent-v1.md 第 26 节）。

C 集成由主控做：

- `app/main.py`：登记解析器、挂路由、建 `toolhub_references` 和 `toolhub_service`；
- `worker/beat_schedule.py`：加 `toolhub-sync-due-tools`，每 5 分钟；
- `app/core/config.py`：生产和预发要求配置 `EGRESS_PROXY_URL`；工具中心的设置项拆到 `config_toolhub.py`；校验失败的报错不带输入值（`hide_input_in_errors`）；
- `app/core/logging.py`：降噪列表加 `httpx2`、`httpcore2`、`mcp`（4.1）；
- `pyproject.toml`：`mcp>=2.4,<3`；
- `make gen-api`；
- `docs/design/iam-v1.md`：登记工具的解析器；
- 部署：Smokescreen、`deploy/README.md`、开发用的 compose 服务；
- 和 agent、runtime 的对接：
  - agent 在 `binding_refs.py` 实现 `ToolhubReferenceSource`，发布校验调 `check_bindings`、`check_http_target`；
  - runtime 的 `nodes/tool.py`、`nodes/http_request.py` 和智能体节点调用 `describe_bindings`、`call_operation`、`http_request`。

## 14 测试

只跑和改动相关的测试，全量由主控收尾时跑一次。

| 类别 | 文件（`backend/tests/…`） | 内容 |
| --- | --- | --- |
| 单元 | `unit/toolhub/test_function_names.py` | 别名生成（中文名、数字开头、超长）；函数名的稳定性、冲突后缀、64 位截断、正则 |
| 单元 | `unit/toolhub/test_definition_hash.py` | 键顺序、空白不影响哈希；`icons`、`_meta` 不参与；annotations 参与 |
| 单元 | `unit/toolhub/test_sync_diff.py` | 新增、哈希不变、变更、改回复核过的定义、消失、原样回来；超过 200 个；非法定义被跳过 |
| 单元 | `unit/toolhub/test_side_effect_defaults.py` | `readOnlyHint` 为真、为假、缺省；没有 annotations |
| 单元 | `unit/toolhub/test_scanning.py` | 每类可疑特征各一例；零宽和双向控制字符被去掉 |
| 单元 | `unit/toolhub/test_results.py` | 各内容类型的转换；结构化结果的包装和校验；截断；密钥脱敏 |
| 单元 | `unit/toolhub/test_error_mapping.py` | 4.5 表里每一行 |
| 单元 | `unit/toolhub/test_schema_validator.py` | 不跟随远程 `$ref`；忽略 `pattern` 和 `format`；类型、必填、枚举照常校验 |
| 单元 | `unit/toolhub/test_egress_rules.py` | 精确主机、一级通配、端口、协议、路径段边界；`..`、`%2e`、`%2F`、反斜杠、`//`；punycode；发布时前缀检查的段边界（8.5） |
| 单元 | `unit/toolhub/test_http_call.py` | 请求头黑名单、CR/LF、凭据和源绑定、`Idempotency-Key`、`Content-Type`、二进制占位、3xx 原样返回、超过 1 MiB |
| 单元 | `unit/toolhub/test_limits.py` | 令牌桶的等待和失败、并发等待超时、熔断开合 |
| 契约 | `contract/test_toolhub_service_contract.py` | `ToolhubService` 的方法和数据类字段与 agent-v1.md 第 7 节一致；runtime 用的假实现也过同一组用例 |
| 集成 | `integration/test_toolhub_pg.py` | 表和迁移；注册时插入默认授权、删除时删掉授权；同步的事务；`SKIP LOCKED` 取到期的工具；唯一约束 |
| 集成 | `integration/test_toolhub_mcp.py` | 用 SDK 写一个假的 MCP 服务，起在本地端口上，测试里放行环回地址，覆盖：<br>- 注册后的操作直接可用；<br>- 改描述后同步，调用被挡，复核后恢复；<br>- 操作消失；<br>- 2025-11-25 带会话的旧服务和会话失效后重建；<br>- `per_binding`：用工具级凭据同步，调用用绑定的凭据；<br>- 幂等键进 `_meta`；<br>- 超时、取消；<br>- `isError`、`input_required`；<br>- `x-mcp-header` 和 `HeaderMismatch` 后重发 |
| 安全 | `security/test_toolhub_ssrf.py` | 注册、连接测试、HTTP 请求节点三个入口，对以下目标都要拒绝：<br>- 内网 IP、云元数据地址；<br>- `localhost` 及其变体、IPv4 映射的 IPv6；<br>- 十进制和八进制写法的 IP；<br>- 先解析到公网、再解析到内网的域名（DNS 重绑定）；<br>- 重定向到内网（MCP 跨源重定向报错，HTTP 节点不跟随）；<br>- 不在允许列表里的端口 |
| 安全 | `security/test_toolhub_limits.py` | 超大 SSE 事件、超过 8 MiB 的 JSON 响应、超大 HTTP 响应都被中断；嵌套过深的 schema、回溯爆炸的正则都不会拖垮进程 |
| 安全 | `security/test_toolhub_secrets.py` | 用 `caplog` 确认凭据和完整地址不进日志；不进 `OperationDescriptor`、接口响应和审计摘要；工具回显的凭据被脱敏；AAD 对不上时解密失败 |
| 安全 | `security/test_toolhub_rug_pull.py` | 描述被偷改后，模型拿到的仍是复核过的描述，而且这个操作复核前不能调用 |
| 安全 | `security/test_toolhub_binding_isolation.py` | 不能用别的智能体的绑定或 HTTP 凭据；`check_bindings` 对别的智能体的绑定报不存在 |
| 安全 | `security/test_iam_route_coverage.py`（已有） | 新路由都被覆盖到 |
| 前端 | `views/tools/**/*.test.ts` | 注册两步流程、待复核徽标、确认弹窗的内容、没有 `tool.manage` 时不显示按钮 |

## 15 待确认（已定）

2026-12-22 已定：全部按推荐做法。

### 15.1 待确认的问题

| # | 问题 | 推荐 |
| --- | --- | --- |
| 1 | OAuth 做不做 | M2.3 不做。M6 先做 client-credentials：SDK 2.4 已经支持，适合机器对机器的服务。按用户走授权码的流程再往后放，到时按规范校验 `iss`（RFC 9207），用 Client ID Metadata Documents |
| 2 | 凭据归属 | MCP 默认平台级共用，可以设成每个绑定自带；HTTP 凭据按智能体，并绑定目标源。架构文档 11.4 写的是「按绑定加密保存」，要同步改 |
| 3 | 白名单从哪来 | MCP 以注册的地址为准，不进白名单；HTTP 请求节点用平台级白名单，由 `tool.manage` 管 |
| 4 | 出口代理选型 | Smokescreen，生产和预发强制配置，知识库的网页抓取也一并经它。代理先只拦地址（内网、环回、元数据网段），端口和域名的放行在平台侧做；代理侧按域名强制放行，等 M3 executor 接入时一起做，由 toolhub 生成名单文件。M3 改为：沙箱另用一个出口代理，由 executor 按每次执行登记授权，不用名单文件（executor-v1.md 第 6 节）。架构文档第 6 节写的是 Squid、Envoy，要同步改 |
| 5 | 内网 MCP 服务 | 用 `TOOLHUB_PRIVATE_CIDRS` 显式放行，默认为空；代理同步放行这些网段 |
| 6 | 迁移编号 | 用 0011，排在 agent、runtime 的 0010 之后，可以调整 |
| 7 | ID 写法 | 用带前缀的写法，和 model_hub 一致；绑定用 `bind_`，和架构文档的示例一致。agent-v1.md 5.3 的示例已改成 `bind_…` |
| 8 | 操作定义变了怎么办 | 严格：复核前不能调用，线上用到它的智能体会失败。宽松的做法是继续按旧定义调用，但服务端行为可能已经变了，不推荐 |
| 9 | 服务地址算不算密钥 | 算。整条加密保存，只显示源和脱敏后的路径 |
| 10 | 操作数和描述的上限 | 每个服务最多 200 个操作，描述最长 8000 个字符，每个 schema 最大 64 KiB |
| 11 | 同步频率 | 按 `ttlMs` 取，夹在 30 分钟到 24 小时之间，默认 1 小时，加抖动；失败时退避 |
| 12 | 调用统计页 | v1 不做，只给指标和最近一次失败的原因 |
| 13 | 查询参数里的凭据（`?key=`） | v1 不支持，免得进访问日志 |
| 14 | 要不要把调用人的身份传给 MCP 服务 | v1 不传。以后用签名断言，或 OAuth 令牌交换（RFC 8693） |
| 15 | 删除工具 | 当前线上版本都没用到它的绑定时，连同绑定一起删；用到了就拒绝 |
| 16 | 非 GET 的 HTTP 请求要不要用户确认 | 不要。地址受白名单限制，请求是搭建者自己画进图里的，不是模型临时决定的；要确认就在前面接一个人工输入节点 |
| 17 | `per_binding` 的工具用谁的凭据同步 | 用注册时填的工具级凭据。各绑定的凭据看到的操作可能更少，调到看不到的操作时返回 `TOOL_FAILED` |
| 18 | 订阅工具列表变化（`subscriptions/listen`） | v1 不订阅，靠定时同步；以后在 worker 里起常驻的订阅任务 |
| 19 | 响应大小上限 | MCP 单个响应体 8 MiB、SSE 单个事件 4 MiB；交给模型的文本 100000 个字符、结构化结果 1 MiB；HTTP 请求节点的响应 1 MiB |

### 15.2 对共享约定的修改建议（已采纳）

第 1–14 条已于 2026-12-22 并入 agent-v1.md 和 admin-agent-v1.md；第 15 条在 M2.3 集成时同步到架构文档。落地时有三处调整：

- 第 1 条：`TOOL_UNAVAILABLE` 也用于 `per_binding` 的绑定还没配凭据。
- 第 2 条：另加 `TOOL_OPERATION_REMOVED`，表示操作已从服务上消失；被管理员停用的操作报 `TOOL_DISABLED`（8.3）。
- 第 4 条：智能体节点只用快照里记的、现在仍在绑定里的操作，搭建者从绑定里去掉的不算失败，和 7.1 一致；剩下的逐个复查，有一个不可调用就整次失败。

| # | 位置 | 建议 | 理由 |
| --- | --- | --- | --- |
| 1 | agent-v1.md 9.2 | 新增运行错误码 `TOOL_UNAVAILABLE`（不可重试），用于工具停用、操作待复核或被停用；`REPUBLISH_REQUIRED` 只留给删除、移除、吊销和权限丢失 | 前一类由管理员处理后马上恢复，提示「需要重新发布」会误导 |
| 2 | agent-v1.md 第 4 节 | 新增问题码 `TOOL_OPERATION_PENDING_REVIEW` | 和「操作不存在」区分开，搭建者知道该找管理员 |
| 3 | agent-v1.md 9.2 | 新增运行错误码 `TOOL_ARGUMENTS_INVALID`（不可重试） | 工具节点的参数不合法时，现在只能报成可重试的 `TOOL_FAILED` |
| 4 | agent-v1.md 12.3 的快照、13.4 | 快照的 `bindings` 里给每个绑定记下发布时暴露的操作：`{"requires_confirmation": true, "operations": [{operation, function_name}]}`。运行时只给模型这些操作和当前可调用操作的交集；复查时按 `(binding_id, operation)` 逐个查，任何一个不可用就整次失败 | 绑定不分版本。不记这一项的话，往绑定里加操作会直接改变线上智能体能用的工具，违背「改草稿不影响线上」；逐个复查才符合「出错就拒绝」 |
| 5 | agent-v1.md 第 4、7 节 | `check_http_target` 改成 `check_http_target(url, *, agent_id=None, credential_id=None)`，顺带检查凭据属于这个智能体，而且源和地址一致；新增问题码 `CREDENTIAL_ORIGIN_MISMATCH` | 发布时要报凭据的问题，现在的接口里没有地方做这件事 |
| 6 | agent-v1.md 2.6、3.3 | HTTP 请求节点的模板按位置编码：<br>- URL 路径里的占位符按路径段做百分号编码；<br>- `query`、`form` 按 `application/x-www-form-urlencoded` 编码；<br>- `json` 请求体里，引号内的占位符做 JSON 字符串转义，裸占位符替换成 JSON 值，发布时检查模板能解析成 JSON；<br>- 请求头的值拒绝 CR、LF | 只做原样替换的话，不可信的值能改写 JSON 的字段、跳出路径（`../`）、注入查询参数或请求头 |
| 7 | agent-v1.md 3.3 | 写明 HTTP 请求节点的 `json` 只在根是对象时有值，数组等其他 JSON 为 `null`，内容仍在 `body` 里；需要时再加 `json_items`（array[object]） | 输出类型是 object，根是数组的响应现在没有定义 |
| 8 | agent-v1.md 3.3 | 写明工具的结构化结果根不是对象时包成 `{"value": …}`，工具节点因此多一个 `value` 输出 | MCP 允许 `structuredContent` 是任意 JSON |
| 9 | agent-v1.md 第 8 节 | 新建绑定的请求体加可选的 `alias`；写明 MCP 的 `config_override` 的写法（9.2）；`GET /tools/{tool_id}/operations` 每项加 `timeout_ms` | 函数名前缀要稳定，允许搭建者指定；节点面板要知道超时上限 |
| 10 | agent-v1.md 5.3 的示例 | `binding_id` 改成 `bind_0193…` 的写法 | toolhub 沿用带前缀的 ID |
| 11 | agent-v1.md 第 4 节 | 新增 warning `SECRET_IN_DSL`：HTTP 请求节点里 `Authorization`、`Cookie`、`X-Api-Key` 这类请求头写的是常量时提示，建议改用凭据 | 草稿和快照对所有编辑者可见，密钥不该写在图里 |
| 12 | agent-v1.md 3.2 | 智能体节点暴露给模型的函数总数设上限 64，发布时检查 | 一个节点最多 10 个绑定、每个绑定最多 50 个操作，不设总数的话可能有 500 个函数；各家模型接口对工具数量都有限制，太多也会挤占上下文 |
| 13 | agent-v1.md 12.3 的快照 | `resources` 加 `http_credentials` | 运行时复查和 7.3 的引用反查都要用；现在只能到调用时才发现凭据被删 |
| 14 | admin-agent-v1.md 4.4 | 绑定弹窗的「需要确认」开关不必在有副作用时锁定为打开：它只管没有副作用的操作，有副作用的操作恒要确认（9.2） | 锁定为打开会把同一绑定里只读的操作也变成每次都要确认 |
| 15 | 架构文档第 6 节、8.2、11.4 | 出口代理的选型改成 Smokescreen；`tool_binding` 的列按本文 2.3 更新；11.4 的「按绑定加密保存」改成第 6 节的分法 | 和本文一致 |

## 16 M2.3 实现时定下的细节

### 16.1 后台接口：复核、绑定、HTTP 凭据、白名单（`admin/review.py`、`bindings_service.py`、`http_credentials_service.py`、`egress_service.py`）

**共用的规则**（`admin/context.py`）

- 新建和 PATCH 的响应头带 `ETag`，和响应体里的 `etag` 相同。没有任何变化的 PATCH 不加 `version`、不记审计、不写 outbox，`etag` 不变。
- 幂等：scope 是「动作名:智能体 ID:用户 ID」，白名单是「动作名:用户 ID」；指纹里的 `SecretStr` 换成 HMAC-SHA256（键由 `session_secret_key` 派生），同一个键只换了令牌也会 409 `IDEMPOTENCY_KEY_CONFLICT`，密钥不进幂等表。
- 失败审计：400、409 用同一个动作名记 `record_rejection`；403 只有 `TOOL_NOT_USABLE` 记一条 `authz.denied`；404、412、428、422 不记。
- 并发：新建、修改绑定依次锁工具行（`FOR SHARE`）、这个智能体的事务级咨询锁（键 `toolhub.bindings:{agent_id}`）、绑定行。工具行最先锁：升级、改工具也是先锁工具行再动绑定行，反过来会死锁。白名单新建也取咨询锁；别名、凭据名重复在保存点里按约束名转成 409，会话还能接着用。
- 可空的 JSONB 列用 `JSONB(none_as_null=True)`：Python 的 None 存成 SQL 的 NULL，不是 JSON 的 null（否则 `approved_definition` 写 None 会撞 `ck_tool_operation_approved_pair`）。
- 应用没装配加密器或 `ToolhubService` 时返回 503 `TOOLHUB_UNINITIALIZED`。

**复核与开关**

- 复核已移除的操作：409 `OPERATION_CHANGED`。已复核的可以再复核一次，用来同时改副作用和启停；副作用的值真的变了，来源才改成 `admin`。
- 停用操作不阻止；审计摘要带 `affected_agents`：当前线上版本里工具节点用到它的、智能体节点整体使用的，按智能体去重。改副作用不数。

**绑定**

- 新建按这个顺序拒绝：工具不存在 404；对工具没有 `use` 403 `TOOL_NOT_USABLE`；工具停用或吊销 409 `TOOL_DISABLED`；凭据不合工具的写法 400；操作不能调用 400；最后在咨询锁里查数量（20 个，409）和别名重复（409）。
- `per_binding` 的工具新建时不带凭据：400 `CREDENTIAL_MODE_MISMATCH`。请求头凭据先查请求头名合不合规（`HEADER_NOT_ALLOWED`），再查和工具的 `auth_header_names` 一一对应（不区分大小写，否则 `CREDENTIAL_KIND_MISMATCH`），存成工具上的写法。
- 修改：加操作时工具必须启用（否则 409 `TOOL_DISABLED`），只去掉操作不要求；去掉操作时，只有 `operations` 不为空、而且和去掉的操作相交的引用才阻止，409 的 `references` 只列这些。
- 凭据：`config_override.credential` 显式传 null 是清空，`per_binding` 的操作随后显示 `CREDENTIAL_NOT_FOUND`；`config_override: {}` 不动凭据。
- 工具改成 `shared`，或 `per_binding` 的工具换了认证方式、请求头名：清掉各绑定自带的凭据（`repo/bindings.py` 的 `clear_binding_credentials`，各绑定 `version` 加 1），和工具的修改在同一个事务里。

**HTTP 凭据**：改 `allowed_origin` 时必须同时填密钥（第 6 节「更换」）。

**白名单**

- 主机：精确主机可以是 IP；`*.` 后面至少两级、不能接 IP，`*` 只能在最前面。
- 路径前缀：非保留字符的百分号编码解开，其余的转成大写，非 ASCII 字符编码成 UTF-8；消掉 `.`、`..` 段；拒绝 `%2F`、`%5C`、反斜杠、`//`、`?`、`#`、空白。执行侧匹配请求地址时用同一套规范化（`canonical_path`），只是不受规则列宽 255 的限制；`normalize_path` 在它外面再查长度，只用于存规则。
- 端口：PATCH 不传不改，显式传 null 改回按（修改后的）协议取默认端口；要在 `TOOLHUB_ALLOWED_PORTS` 里（2.5）。

**目标检查**：URL 原样交给 `check_http_target`（8.5）；返回认不出的问题码时按 `HTTP_TARGET_NOT_ALLOWED`；不记审计。

**审计动作名**：`toolhub.operation.update`、`.approve` 记在工具上；`toolhub.binding.*`、`toolhub.http_credential.*`（create、update、delete）记在智能体上，摘要分别带 `binding_id`、`credential_id`；`toolhub.egress_rule.*` 记在规则上（资源类型 `egress_rule`）。

### 16.2 后台页面：工具列表与注册、工具详情、白名单（`views/tools/`）

- **复核**：确认框要放进差异视图，`confirm.ts` 的 message 只接受字符串，所以另做 `ApproveDialog`，里面有「有副作用」「启用」两个开关，对应 approve 请求体的两个字段。差异按段比较（标题、描述、输入结构、输出结构、标注）：结构按键排序后的 JSON 逐行比较，离改动超过 3 行的折叠，变化过大时退化成整段删掉再加上。复核时 409 `OPERATION_CHANGED`：提示后关掉弹窗，重新拉抽屉的数据。
- **只有 `tool.read` 的人**：操作页签改用 `GET /tools/{id}/operations`，只列可调用的操作，开关只读、没有「启用」列，抽屉直接用这一行的数据；不请求目录和操作详情，也不显示写按钮。
- **删除**：先拉引用，线上版本还在用时直接提示「N 个智能体的线上版本还在用它，不能删除」；并发下的 409 `TOOL_IN_USE` 也有文案。删除只放在列表行内，详情页头只有「同步」「停用／启用」。
- **注册对话框**：地址或认证改了，上次的连接结果作废，进行中的测试中止；重新连接后名字和哈希都没变的操作保留上次的选择；重名（409）回到第一步，错误挂在名称下；`Idempotency-Key` 在弹窗打开时生成一次，重试沿用；注册成功后跳到详情页。
- **开关**：已移除的操作开关锁定；启用、副作用从没有改成有，都不弹确认。同步失败也重新拉数据，让「连接失败」显示出来。
- **设置与更换连接**：设置只提交改了的字段，超时按整秒比较；名称为空时「保存」不可用。更换连接时地址、令牌留空表示不改；改请求头时每个值都要重填；什么都没改时「保存」不可用。
- **白名单**：端口留空表示用默认端口，占位随协议显示 443 或 80；编辑时按实际生效的端口比较，清空就传 null；路径前缀自动补上开头的 `/`；重复、不合规的错误挂在主机字段下。
- **错误的 detail**：`MCP_CONNECT_FAILED`、`TOOL_URL_NOT_ALLOWED`、`HEADER_NOT_ALLOWED`、`EGRESS_RULE_INVALID`、`CREDENTIAL_MODE_MISMATCH`、`CREDENTIAL_KIND_MISMATCH` 把后端给的（已脱敏的）detail 接在文案后面（`views/tools/problems.ts`）。
- 认证请求头名限 64 位，共用的请求头编辑器限 128，`toolForm.ts` 另加长度检查。

### 16.3 MCP 客户端、注册与同步（`mcp/`、`admin/tools_*.py`、`admin/sync*.py`）

**传输与连接**

- 有代理时走代理；没有时钉住校验过的 IP：把 URL 的主机换成 IP，再用 `sni_hostname` 扩展保留原主机名（SNI 和 `Host` 不变），一个 IP 连不上换下一个，跨源请求拒绝。没有改写 httpcore 的 `NetworkBackend`：重写 `connect_tcp(timeout=)` 会触发 ruff 的 ASYNC109。
- 不读环境变量、不跟随重定向，支持私有 CA；响应体按解压后的字节计数，超过 8 MiB 中断；每次调用单独设读超时，并记下 HTTP 状态码。
- 连接池按 (tool_id, 凭据指纹, 工具版本) 复用，LRU，闲置 300 秒回收，最多 200 个；会话失效时重建一次；没有副作用的操作在请求发出前就连不上时重试一次；幂等键放进 `_meta`。
- 结果按复核过的 `outputSchema` 校验，根不是对象的包成 `{"value": …}`（同 `output_schema_of`）；先脱敏再截断。脱敏是递归替换值里出现的密钥，长的先换；没用 core 的 `redact_value`，它按键名遮，会把 `next_token`、`input_tokens` 这类键也遮掉。

**发现与同步**

- 发现一律用 auto 模式，整体超时 15 秒（同连接测试），同步也一样；分页顺序取，最多 256 页，操作超过 200 个截断并给提示。
- 跳过不合规的定义并给提示：名字不合规或重名（`INVALID_NAME`）、根不是对象、超过 32 层、超过 64 KiB、`x-mcp-header` 写错。嵌套超过约 250 层的 JSON 会被 SDK 的解析器整体拒掉，这时整个列表按协议错误失败；SDK 自己丢掉 `x-mcp-header` 写错的工具时给不出提示。
- 描述截到 8000 字符；按规范化后的定义算哈希；副作用的初值取自 annotations。可疑文字的不可见字符另加 Tag 字符（U+E0000–E007F）。
- `UNSUPPORTED_PROTOCOL_VERSION` 也要求重新同步。
- 定时同步：用 SKIP LOCKED 加 600 秒的租约每批领 20 个，逐个工具分开读写，工具的 `version` 在这期间变了就丢掉这次结果；记系统审计和 outbox 事件。同步不增加工具的 `version`；手动同步失败用独立事务记下，请求按 502 回滚也不丢。

**注册与修改**

- 注册先校验地址再查重名：地址不合规的 400 排在重名的 409 之前。注册在同一个事务里调 `grant_everyone_use`，默认授权记进审计。
- 启用时把 `next_sync_at` 设为现在；停用只对启用中的工具生效，不拦，返回 `affected_agent_count`。
- 改成 `shared`、`per_binding` 的工具换了认证方式或请求头名时，清掉各绑定自带的凭据，个数记进审计摘要的 `cleared_binding_credentials`。
- 删除有引用时 409 `TOOL_IN_USE`；没有时连同授权（`delete_tool_grants`）一起删，只发一条 `toolhub.tool.changed`（`deleted: true`，带 `binding_ids`），不逐个绑定发事件。
- 工具相关的审计都记在资源类型 `tool` 上；引用页签每个绑定一行，线上版本没用到的 `in_use` 为 false、`version` 为 null。

**指标**：`ap_toolhub_sync_total{status}`、`ap_toolhub_operation_changes_total{tool_id, kind}` 在 api 进程的注册表上按需登记。worker 进程现在没有指标出口（知识库、运行也一样），定时同步不计数，等 worker 的指标方案一起解决。

### 16.4 执行：描述、检查、调用与 HTTP 请求（`execution/`、`repo/execution.py`）

**描述与检查（8.2、8.3）**

- 每个方法一个只读短会话、两条查询；`check_bindings` 在同一个会话里调一次 `batch_allowed_actions`。仓储都按 `agent_id` 过滤，拿到行以后再用 `belongs_to` 核对一遍。
- 能不能调用用 16.1 的同一组函数（`binding_rules.py`），另补一条：操作不在绑定里报 `TOOL_OPERATION_NOT_FOUND`。发布人的使用权排在工具状态（吊销、停用）之后、缺凭据之前。有参数化测试穷举工具状态、凭据模式、复核状态、是否启用的组合，断言两边一致。
- 描述只列可调用的操作，顺序同画布；描述截到 8000 字，`tool_name` 取工具名。

**调用（8.4）**

- 每次调用都重查能不能调用，不缓存。顺序：参数校验 → 确认 → 截止时间 → 熔断 → 限流（先绑定的桶，再工具的桶）→ 并发 → 解密服务地址和凭据（行 id 作 AAD）→ 服务地址的源必须等于登记的 `server_origin` → 地址检查（5.2）。
- 超时取工具的 `timeout_ms` 和运行剩余时间中较小的，外面再套 2 秒保护；结果按这次用到的密钥再脱敏一遍。
- 参数校验没用 jsonschema 库，自己写了校验器（`schema_run.py`、`schema_keywords.py`、`schemas.py`）：jsonschema 没有类型标注，还会执行 `pattern` 里的正则。深度最多 64 层、最多 100000 步，问题最多列 5 条，不回显参数值。请用户确认前的校验（agent-v1.md 27.5）用的是同一个 `validate_arguments`。
- 熔断：只有连不上、服务端出错、超时记失败，到了服务那一步的其余结果都记成功，本地就拒掉的不计；连续 5 次失败断开，30 秒后放一次试探。
- 限流和并发：令牌桶的键是 `ratelimit:toolhub:tool:{id}`、`ratelimit:toolhub:binding:{id}`，令牌最多等 1 秒，并发位最多等 5 秒。Redis 不可用时退回进程内的桶和去重，记一条警告。
- `last_call_error`：确认能调用以后的失败才写，先脱敏、截到 512 字，同一工具 60 秒内只写一次（`toolhub:call_error:{tool_id}`）。不能调用而被拒的、运行剩余时间已经用完的不写：前者没调到，后者不是工具的问题。写它和 `next_sync_at` 时不改 `version`，也不动 `updated_at`。
- 排同步按冷却期去重（`toolhub:resync:{tool_id}`）。
- 有副作用的操作用 `record_detached` 记 `toolhub.operation.call`，摘要只有参数的键名（最多 50 个，每个截到 64 字），调用中被取消的也记。

**HTTP 请求节点（8.5、8.6）**

- 目标检查改成收地址模板原样（8.5）。原来的约定是调用方截到第一个占位符再传，截出来的前缀分不清后面还有没有占位符：`https://h/v1` 配规则 `/v1`，发布时会被拒，运行时却放行。现在 agent 的发布校验、运行时复查、后台的即时检查接口和画布都传模板原样，由 toolhub 截。
- 请求路径和规则用同一套规范化（`canonical_path`），但不受规则列宽 255 的限制，长路径照常放行。
- query 按 form-urlencoded 编码后接在地址后面；请求头的值再查一遍 CR、LF、NUL，只能是 ASCII，最多 20 个，每个值最多 8 KiB。超时取 `min(节点 timeout_ms, 运行剩余时间)`。
- 不跟随重定向：给 core 的 `send_with_safe_redirects` 加了 `follow_redirects` 参数，默认 True，其余行为不变。
- 请求头：搭建者写的 Content-Type 优先，User-Agent 丢掉；凭据覆盖同名请求头；非 GET 请求没写 Idempotency-Key 时补上。非 2xx、3xx 都算 succeeded；代理的拒绝从 ProxyError 或响应头 `x-smokescreen-error` 识别。
- 地址解析：直连和走代理都要在本地解析得到，解析不到就拒绝（原因记为 dns），超时 5 秒。只缓存解析成功的结果，60 秒，最多 1024 个，命中时照样按当前设置重新校验 IP。
- 运行时凭据不存在或不属于这个智能体报 `REPUBLISH_REQUIRED`。说明里不带完整地址、IP 和凭据。

**装配与关停**

- api 关停时调 `close_toolhub_service`：关掉 HTTP 请求节点的客户端；用过本进程共用的 MCP 连接池时一起关（`close_shared_client_pool`），之后再取会新建一个。出错只记日志，不挡后面的收尾。
- worker 不调：上下文按进程缓存，进程退出时由系统回收，MCP 会话不发 DELETE，服务端按超时清掉。

**调节项**：上面的数字都是模块常量，没有加配置项。

## 附录：参考资料

MCP 规范与 SDK（2026-12-22 核对）：

- [MCP 2026-07-28 发布说明](https://blog.modelcontextprotocol.io/posts/2026-07-28/)：去掉协议层会话、`Mcp-Method` 和 `Mcp-Name` 请求头、列表结果带 `ttlMs` 和 `cacheScope`、MRTR、废弃动态客户端注册
- [Streamable HTTP 传输](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md)：请求头镜像、`x-mcp-header`、`HeaderMismatch`、关闭连接即取消、兼容旧版本的探测方式
- [Tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md)：工具名规则、`structuredContent` 与 `outputSchema`、两类错误、「annotations 不可信」的要求
- [Schema 参考](https://modelcontextprotocol.io/specification/2026-07-28/schema.md)：`ToolAnnotations` 各字段的默认值（`readOnlyHint` 默认 false，`destructiveHint` 默认 true）
- [Caching](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching.md)：`ttlMs` 是新鲜度提示，主动轮询要加抖动和退避
- [安全实践](https://modelcontextprotocol.io/specification/2026-07-28/basic/security_best_practices.md)：禁止令牌透传、SSRF 的缓解措施（拦内网网段、逐跳校验重定向、出口代理、DNS 钉扎），点名推荐 Smokescreen
- [Python SDK v2 新特性](https://py.sdk.modelcontextprotocol.io/whats-new/index.md)、[迁移指南](https://py.sdk.modelcontextprotocol.io/migration/index.md)：`Client` 取代 v1 的三层，默认先探测 `server/discover`、不支持再退回 `initialize`；HTTP 客户端改用 httpx2，TLS 用系统信任库；传入自建 httpx2 客户端的写法
- [python-sdk 发布记录](https://github.com/modelcontextprotocol/python-sdk/releases)：
  - 2.2.0（9 月 7 日）：重定向只在服务地址的源内跟随；`outputSchema` 里的 `$ref` 只在这个 schema 内解析；
  - 2.3.0（10 月 2 日）：`streamable_http_client` 加 `max_sse_event_size`；`HeaderMismatch` 后重新取列表、重发一次；
  - 2.4.0（12 月 18 日）：新增 `mcp.client.oauth`，含 client-credentials；
  - 2.4.1（12 月 21 日）：服务端解析请求体时限制嵌套深度，客户端读响应不受它保护，所以平台自己限长（4.1）
- 本仓库 `backend/.venv` 里已安装的 `mcp` 2.4.0：`Client` 的 `mode`、`validate_tool_results`、`prior_discover`，`call_tool(read_timeout_seconds, meta)`，`streamable_http_client` 的参数，跨源重定向不跟随的处理

出口代理：

- [Smokescreen](https://github.com/stripe/smokescreen)：Stripe 的 SSRF 防护出口代理，MIT 许可

已知攻击：

- [MCP Security Notification: Tool Poisoning Attacks](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)（Invariant Labs，2025-04-01）：工具描述投毒、事后偷改描述（rug pull）、跨工具影响（tool shadowing）。示例用 `<IMPORTANT>` 标签藏指令，并在描述里改写别的工具的行为
- 令牌透传、混淆代理：见上面的规范安全实践

本仓库：

- `backend/app/core/http_safety.py`（SSRF 校验、DNS 钉扎、逐跳重定向、限长读取）
- `backend/app/core/crypto.py`（信封加密、脱敏）
- `backend/app/core/redis.py`（`TokenBucketLimiter`）
- `backend/app/core/http_client.py`（`CircuitBreaker`）
- `backend/app/iam/resources.py`、`backend/app/knowledge/resources.py`（资源解析器）
- `backend/app/model_hub/admin/references.py`（引用登记）
- `deploy/egress/whitelist.conf`（出口拒绝网段模板）
