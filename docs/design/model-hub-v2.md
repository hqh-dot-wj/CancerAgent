# 模型中心 v2：用量与花费、管理闭环

承接 [admin-knowledge-v1.md](admin-knowledge-v1.md) 第 5 节（模型中心页面 v1）和 [architecture.md](../architecture.md) 第 10.5 节（模型网关）。v1 只有「新建、列表、测连通」；这一轮补两件事：

- **用量看得见**：`model_usage_log` 一直在记，但只写不读，失败的调用不记，知识库发起的调用也不知道是哪个库、做什么用。
- **管理闭环**：供应商、凭据、节点、模型、路由都能改、能停、能删，凭据能换 Key，向量空间能看引用、建时自动探测维度。

不在这一轮：模型使用授权（IAM 已有动作，网关不查）、平台预算与额度、按智能体和部门统计（要等运行时接入）、日汇总表、向量空间删除。

## 0 已定决策

1. 停用随时可以；删除只允许没被引用的，有引用时返回 409。前端在确认框里先拉引用列表，有引用就不给删。
2. 计量口径是「上游调用」：一次请求一行。成功行沿用现有写法；失败行这一轮新增（第 4 节）。全部命中查询向量缓存、没调上游的请求不记行。
3. 历史流水没有知识库、用途、请求目标，这几列为空。按库、按用途的统计从上线后开始；界面上空值归为「未标注」，不另加说明。
4. `kb_id`、`document_id` 是普通字符串列，不加外键：模型中心不能依赖知识库（import-linter「model_hub 与 toolhub 不反向依赖上层业务模块」）。
5. 用量聚合直接查流水表，靠索引和「时间范围不超过 92 天」控制开销。日汇总表留到行数上来以后。
6. 供应商的预设、托管类型、鉴权方式，模型的供应商、类别、模型名，路由的别名、类别，都不能改：改了等于换了一个东西，删了重建。其余字段可改，单价只影响之后的调用。
7. 凭据的「启用」同时负责恢复：对已停用、无效、额度用尽、冷却中的凭据都是「回到正常、清零失败计数、清掉 Key 池冷却」。不单设「恢复」接口。自动恢复的规则以 MH-B1 为准（额度用尽冷却到期后自动重试，无效要人工启用或换 Key）。
8. 向量空间仍然不可修改，这一轮也不做删除：空间的分区和退役由知识库换模型流程管理，见 knowledge-v1.md 第 9 节。

## 1 已在做（第一波，不在本文范围）

| 代号 | 内容 | 第二波依赖它的地方 |
| --- | --- | --- |
| MH-B1 | 凭据恢复规则（第 0 节第 7 条）、凭据成功后复位、冷却过期后的显示状态；连通测试只走被测模型自己这一条渠道，OCR 等类别不再假报成功；向量空间重名、路由别名并发、同一供应商重复模型名返回 409；升级模型校验；向量类路由、mTLS、缺请求头的自定义请求头鉴权直接拒绝；向量化与向量探针检查模型和供应商的状态 | MH-B4 的凭据单测、路由测试在它的单渠道探针上扩展 |
| MH-F1 | 新建表单补齐全部字段；拆出 `ProviderFields`、`ModelBasicFields`、`ModelPricingFields`、`ModelLimitsFields`、`CredentialTable`、`EndpointTable`、只读的 `ModelDrawer`；路由表单补经济模型和描述；新错误码配文案 | MH-F3 的编辑弹窗复用这些字段组件，行操作加在这两张表和抽屉上 |

第二波等这两项合并后再开工。

MH-B1 已完成（2026-12-21），第二波要知道的：

- 凭据复位现在借用端口上已有的 `mark_credential_cooldown(status=enabled)`，仓储转去调 `repo.reset_credential_status`。MH-B4 在 `ModelHubManageStore` 上加明确的 `reset_credential_status`，「启用」接口和执行内核都改用它，`CachedModelHubStore` 和测试替身同步改。
- `execution.py` 新增了 `pin_channel(model_id)`（ContextVar，用来锁定单一渠道）和成功后复位的钩子 `handle_cred_success`。MH-B2 改 `record_usage_and_span`、`handle_cred_error` 时不要动这两处。
- 驱动的 `embed` 和 `probe_embedding_model` 的 `dims` 改成可空，为 None 时不发维度参数。第 6.7 节的维度探测直接用它。
- `admin_service.py` 里有几条基线违规已经修掉（`test_model_connectivity` 的超长、return 过多、魔法数字，`create_route` 少了 1 个魔法数字），需要维护者跑 `--update-baseline` 收缩基线。

## 2 数据模型（迁移 `20261222_0008`）

### 2.1 `model_usage_log` 新增列

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `kb_id` | `varchar(64) null` | 发起调用的知识库 id（UUID 的字符串形式） |
| `document_id` | `varchar(64) null` | 发起调用的文档 id；检索类调用为空 |
| `purpose` | `varchar(32) null` | 用途，取值见第 3.2 节；空 = 未标注 |
| `requested_target` | `varchar(160) null` | 调用方请求的目标：路由别名（`@ocr`）、模型 id，或向量化的 `space:<id>`。和 `model_id` 不同时就是走了路由或备用 |

改动的列：`provider_id`、`model_id` 改为可空。失败发生在选出候选之前时（路由不存在、驻留不满足、没有可用模型），没有供应商和模型可记，只记 `requested_target` 和错误码。

`repo.record_usage` 用 `asdict(entry)` 直接落表，所以 `UsageLogRecord` 的字段名必须和列名一致（第 3.1 节）。

### 2.2 新增索引

| 索引 | 定义 | 用途 |
| --- | --- | --- |
| `ix_model_usage_created_brin` | `USING brin (created_at)` | 全局时间范围的汇总、趋势；流水只追加，BRIN 体积小 |
| `ix_model_usage_kb_created` | `(kb_id, created_at) WHERE kb_id IS NOT NULL` | 按知识库筛选、知识库页的花费 |
| `ix_model_usage_provider_created` | `(provider_id, created_at)` | 按供应商筛选 |
| `ix_model_usage_cred_created` | `(credential_id, created_at) WHERE credential_id IS NOT NULL` | 按凭据筛选 |
| `ix_model_usage_user_created` | `(user_id, created_at) WHERE user_id IS NOT NULL` | 按用户筛选 |
| `ix_model_usage_target_created` | `(requested_target, created_at) WHERE requested_target IS NOT NULL` | 按路由筛选 |

已有的 agent、部门、模型三个 `(…, created_at)` 索引保留。明细按 `id DESC` 翻页：id 是 UUIDv7，和时间同序，走主键索引。

### 2.3 迁移

- 文件 `backend/migrations/versions/20261222_0008_model_usage_attribution.py`，`revision = "20261222_0008"`，`down_revision = "20261221_0007"`。
- 加列都是可空、无默认值，PostgreSQL 只改目录、不重写表。`ALTER COLUMN … DROP NOT NULL` 同样不重写。
- BRIN 和部分索引用普通 `CREATE INDEX`：流水表现在很小，`CONCURRENTLY` 要脱离事务，不值得。
- downgrade 删索引、删列，`provider_id`、`model_id` 改回非空前先删掉这两列为空的行。
- `tests/integration/test_model_hub_usage_migration_pg.py` 会比对 ORM 与迁移，`tables.py` 要同步。

## 3 归属与用途

### 3.1 字段

`domain/ir.py` 的 `AttributionContext` 增加（默认都是 `None`，现有调用方不用改）：

```python
kb_id: str | None = None
document_id: str | None = None
purpose: UsagePurpose | None = None
```

`domain/ports.py` 的 `UsageLogRecord` 增加同名的 `kb_id`、`document_id`、`purpose: str | None`，以及 `requested_target: str | None`；`provider_id`、`model_id` 改为 `str | None`。

`execution.record_usage_and_span` 已经拿到 `attribution` 和 `requested_target`，从中填这四个字段，不加参数（函数在基线里有 `PLR0913`，加参数不加新违规，但没必要）。

### 3.2 用途（`domain/enums.py` 的 `UsagePurpose`）

| 取值 | 含义 | 谁来填 |
| --- | --- | --- |
| `ingest_embed` | 入库向量化：解析后的分块、在线改段、手工补段、FAQ 导入、绑定问法 | 知识库 |
| `ocr` | 文档 OCR | 知识库 |
| `figure_describe` | 图片理解 | 知识库 |
| `question_generate` | 为段落生成关联问法 | 知识库 |
| `space_backfill` | 换向量模型时回填新空间 | 知识库 |
| `hit_test` | 命中测试里的查询向量、重排、查询改写 | 知识库 |
| `eval_run` | 运行评测时的检索 | 知识库 |
| `eval_synthesize` | 合成评测题 | 知识库 |
| `retrieval` | 运行时检索（智能体对话里调知识库）；现在还没有调用方 | 知识库，运行时接入后 |
| `chat` | 智能体对话；预留 | 运行时 |
| `connectivity_test` | 模型、凭据、路由的连通测试，向量空间建时探测维度 | 模型中心 |

同一用途下再按 `category` 分，就能区分查询向量（embedding）、重排（rerank）、改写（llm）。界面上「检索」读数 = `hit_test` + `eval_run` + `retrieval`。

### 3.3 知识库调用点（K-B1 做，这里只定接口）

审计时找到的调用点，K-B1 逐个补上 `kb_id`、`document_id`、`purpose`：

| 文件 | 用途 | `document_id` |
| --- | --- | --- |
| `ingest/embedding.py` | `ingest_embed` | 有 |
| `paragraph_chunks.py`、`paragraph_questions.py` 的向量化 | `ingest_embed` | 有 |
| `paragraph_questions.py` 的生成 | `question_generate` | 有 |
| `ingest/ocr_stage.py` | `ocr` | 有 |
| `ingest/figure_stage.py`、`ingest/figures/prompt.py` | `figure_describe` | 有 |
| `spaces/backfill.py` | `space_backfill` | 有（按批次的文档） |
| `retrieval/models.py`、`retrieval/rerank.py`、`retrieval/query_rewrite.py`、`retrieval/service.py` | `hit_test` 或 `eval_run`，由调用方传入；默认 `hit_test` | 空 |
| `eval_synthesize.py` | `eval_synthesize` | 空 |

### 3.4 查询向量缓存

- 全部命中：不调上游，不记行（第 0 节第 2 条）。
- 部分命中：照常记一行，在 `usage_metrics` 里加 `{"cache_hits": n}`。
- 命中率这一轮不上界面。

## 4 失败调用的计量

新文件 `app/model_hub/usage_recorder.py`，由 `service.py` 在网关外层包一层，不进 `execute_unary`（它的嵌套违规基线已经是 6）。

```python
class UsageFailureRecorder:
    def __init__(self, store: ModelCatalogStore) -> None: ...

    async def guard[T](
        self,
        call: Awaitable[T],
        *,
        category: ModelCategory,
        requested_target: str,
        attribution: AttributionContext,
    ) -> T:
        """call 抛出模型中心的错误时记一行 status=error 再原样抛出；成功时什么都不做（成功行由网关记）。"""
```

- 包哪些：`service.py` 里的 `chat`、`embed`、`rerank`、`moderate`、`transcribe`、`synthesize`、`parse_document`、`submit_document_parse_job`、`submit_media_job`。流式的 `chat_stream`、`synthesize_stream` 包在迭代器外层：迭代中途抛错且网关还没记成功行时记一行。
- 不包：`poll_*`。轮询出错多数会重试；作业的终态失败已经由 `doc_jobs.py` 记（带幂等键）。
- 记哪些错误：`ModelGatewayError` 和模型中心自己抛的 `AppError`（如 `ROUTE_TARGET_MODEL_NOT_FOUND`）。其他异常是程序错误，不记，照常抛出。
- 记在哪个模型上：`execution.handle_cred_error` 是每次尝试失败都经过的地方。在它开头给异常记上本次尝试的 `provider_id`、`model_id`、`credential_id`（`ModelGatewayError` 加一个可选属性 `attempt`），重试会覆盖成最后一次。没有 `attempt` 时，两列留空。
- 字段：`status="error"`、`error_code=exc.code`、`latency_ms` 从 guard 开始计，token 和费用为 0，`transition` 记 `"failed"`。
- 写法：走 `store.record_usage`，它用独立事务（`_run_autonomous_write`），请求回滚也不丢。
- 失败行不进 Prometheus 的 token 计数；另加 `ap_llm_calls_total{provider, model, status}`，成功和失败都计。

## 5 用量接口

前缀 `/api/admin/v1/model-hub/usage`，代码在 `api/usage.py`。

### 5.1 通用查询参数（`UsageQueryIn`，放在 query string）

| 参数 | 说明 |
| --- | --- |
| `since`、`until` | `datetime`。默认 `until = now`、`since = until − 7 天`；`since >= until` 返回 400 `MODEL_USAGE_RANGE_INVALID`；超过 92 天返回 400 `MODEL_USAGE_RANGE_TOO_LARGE` |
| `provider_id`、`model_id`、`requested_target`、`category`、`purpose` | 等值筛选。`purpose=none` 表示未标注 |
| `credential_id`、`kb_id`、`document_id`、`user_id` | 等值筛选，要 `model.manage`（第 5.3 节） |
| `status` | `ok` / `error` |

### 5.2 四个接口

```python
class UsageTotals(BaseSchema):
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_input_tokens: int
    cost_cny: float
    unit_quantity: dict[str, float]   # 非 Token 用量按计量单位合计，如 {"pages": 120}
    estimated_calls: int              # 用量是估算的调用数
    p50_latency_ms: float | None      # 只算成功的调用；没有成功调用时为 None
    p95_latency_ms: float | None
```

| 方法与路径 | 参数 | 响应 |
| --- | --- | --- |
| `GET /usage/summary` | 通用参数 | `UsageSummaryOut(UsageTotals)`，另带 `since`、`until` |
| `GET /usage/groups` | 通用参数 + `group_by`（`model`、`provider`、`route`、`category`、`purpose`、`kb`、`user`、`credential`）+ `limit`（1–200，默认 50） | `UsageGroupsOut { group_by, items: list[UsageGroupRow], others: UsageTotals \| None }` |
| `GET /usage/trend` | 通用参数 + `granularity`（`day` / `hour`）+ `tz`（默认 `Asia/Shanghai`） | `UsageTrendOut { granularity, tz, points: list[UsageTrendPoint] }` |
| `GET /usage/records` | 通用参数 + `cursor` + `limit`（1–100，默认 20） | `CursorPage[UsageRecordOut]` |

- `UsageGroupRow(UsageTotals)` 多两个字段：`key: str | None`（空 = 未标注）、`label: str | None`。
  - `label` 的取法：模型取显示名，供应商取名称，凭据取「标签 · 前缀」，路由就是别名，知识库取库名。
  - 知识库名由知识库登记的端口提供（第 6.8 节），查不到时为 `None`。用户名后端不填（`None`），前端按 id 批量查名（第 11 节第 3 条）。
  - `items` 按 `cost_cny` 降序、再按 `calls` 降序；`limit` 以外的合并进 `others`。
- `group_by=route` 按 `requested_target` 分组，只统计以 `@` 开头的值。
- `UsageTrendPoint`：`bucket_start, calls, failed_calls, input_tokens, output_tokens, cost_cny`。
  - 按 `date_trunc(granularity, created_at AT TIME ZONE tz)` 分桶，空桶补 0。
  - `hour` 要求时间范围不超过 7 天，否则返回 400 `MODEL_USAGE_RANGE_TOO_LARGE`；`tz` 不是合法时区返回 400 `MODEL_USAGE_TZ_INVALID`。
- `UsageRecordOut` 有这些字段：
  - 标识与归属：`id, created_at, provider_id, provider_name, model_id, model_label, credential_id, category, purpose, requested_target, kb_id, document_id, user_id`；
  - 用量与费用：`input_tokens, output_tokens, reasoning_tokens, cached_input_tokens, billing_unit, unit_quantity, cost_cny`；
  - 过程与结果：`latency_ms, ttft_ms, transition, transition_reason, status, error_code, estimated_usage`。
  - 按 `id DESC` 排序，游标的 `sort_value` 是 `created_at`。

### 5.3 权限

| 用法 | 权限 | 理由 |
| --- | --- | --- |
| `summary`、`trend`；`groups` 按 `model`、`provider`、`route`、`category`、`purpose` | `model.read` | 和模型列表同级的信息；模型列表的「近 7 天」两列要用 |
| `groups` 按 `kb`、`user`、`credential`；用 `credential_id`、`kb_id`、`document_id`、`user_id` 筛选；`records` | `model.manage` | 凭据前缀本来就只给管理者；按人、按库的花费会暴露别人的使用情况和库名 |

- 实现：路由挂 `model.read`，函数里用 `Principal.has("model.manage")` 判断。不够时返回 403，并按 IAM 现有写法 `record_denied`。
- 知识库页上的本库花费不走这里，由知识库自己的接口提供（K 线），守卫是知识库的 `view`。它调模型中心门面上的 `usage.summary` 和 `usage.groups`，门面方法不判权限，由调用方负责。

### 5.4 实现

- 新端口 `UsageQueryStore`（放 `domain/ports.py`），实现 `SqlAlchemyUsageQueryStore` 在新文件 `usage_repo.py`。不扩 `ModelHubAdminStore`，免得 `CachedModelHubStore` 和测试替身逐个补方法。
- 端口方法：`summary(query)`、`groups(query, group_by, limit)`、`trend(query, granularity, tz)`、`records(query, cursor, limit)`。输入用 `domain/usage.py` 里的纯数据类 `UsageQuery`。
- 分位数用 `percentile_cont(…) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok')`。
- `label` 批量查：每次一条 `IN` 查询，不在循环里查库。
- 门面：`ModelHubService.usage` 返回 `ModelHubUsage`（`admin/usage.py`），方法与端口一一对应，返回 schema 对象。

## 6 管理接口

### 6.1 通用

- 前缀 `/api/admin/v1/model-hub`。写接口一律挂 `model.manage`；读接口按资源沿用 v1（供应商要 `manage`，其余 `read`）；引用列表要 `manage`（含知识库名）。
- 每个写操作都写审计（`record_audit`，和业务同一事务）。summary 只放字段名和前后状态，不放 Key、请求头值。
- 写完调 `CatalogSnapshotCache.invalidate(scope)`，按资源用 `providers`、`models`、`spaces`、`routes`；跨实例走现有的 Pub/Sub 失效。
- 凭据的启用、换 Key、删除之后，调 `key_pool.clear_state_async(credential_id)` 清掉冷却。换 Key 还要清这把凭据的 OAuth2 令牌缓存和百度 AIP 令牌缓存。
- 新端口 `ModelHubManageStore`（`domain/ports.py`），实现 `SqlAlchemyManageStore` 在新文件 `manage_repo.py`；门面 `ModelHubService.management` 返回 `ModelHubManagement`（`admin/management.py`）。
- 修改接口用 PATCH：字段不传 = 不改；可空字段显式传 `null` = 清空。schema 用 `model_fields_set` 区分两者。

### 6.2 供应商

| 方法与路径 | 请求 | 响应 | 审计 |
| --- | --- | --- | --- |
| `GET /providers/{provider_id}` | — | `ProviderOut` | — |
| `PATCH /providers/{provider_id}` | `ProviderUpdateIn` | `ProviderOut` | `model_hub.provider.update` |
| `POST /providers/{provider_id}/disable`、`/enable` | — | `ProviderOut` | `model_hub.provider.disable` / `enable` |
| `DELETE /providers/{provider_id}` | — | 204 | `model_hub.provider.delete` |
| `GET /providers/{provider_id}/references` | — | `ReferencesOut` | — |

- `ProviderUpdateIn`：
  - 可改：`name, data_residency, chat_protocol, embed_protocol, rerank_protocol, dialect, base_url, rerank_url, proxy_url, custom_headers, rate_limits, embed_batch_limit`；
  - 地址的出网校验和新建一致（`validate_configured_endpoint_url`）；
  - 鉴权方式为 `custom_headers` 时，不能把 `custom_headers` 改成空。
- 删除：
  - 名下还有模型时返回 409 `MODEL_HUB_RESOURCE_IN_USE`；
  - 凭据、节点随供应商级联删除（外键是 `CASCADE`）；
  - 引用列表就是名下的模型。

### 6.3 凭据

| 方法与路径 | 请求 | 响应 | 审计 |
| --- | --- | --- | --- |
| `PATCH /providers/{pid}/credentials/{cid}` | `CredentialUpdateIn { label?, weight?, priority? }` | `CredentialOut` | `model_hub.credential.update` |
| `POST …/{cid}/disable` | — | `CredentialOut` | `model_hub.credential.disable` |
| `POST …/{cid}/enable` | — | `CredentialOut` | `model_hub.credential.enable`（summary 带原状态） |
| `POST …/{cid}/rotate` | `CredentialRotateIn { api_key: SecretStr }` | `CredentialOut` | `model_hub.credential.rotate`（只记新旧前缀） |
| `POST …/{cid}/test` | query `model_id`（必填，须属于这个供应商） | `ConnectivityTestOut` | `model_hub.credential.test` |
| `DELETE …/{cid}` | — | 204 | `model_hub.credential.delete` |

- 启用：`status=enabled`、`consecutive_failures=0`、`cooldown_until=null`，保留 `last_error`。界面只在失败计数大于 0 时显示最近错误。
- 换 Key：
  - 校验同新建（`validate_credential_secret`）；
  - 重新加密、更新前缀，状态回到正常、失败计数清零。
- 单测：
  - 在 MH-B1 的单渠道探针上指定这把凭据。`execute_unary` 已有 `preferred_credential_id`，冷却中、无效的凭据也会直接用它；
  - 网关透传这个参数的改动由 MH-B2 做（它在第二波拥有 `gateway.py`）。
- 删除不查引用：流水里留着 `credential_id`，历史照样能查。

`CredentialOut` 新增 `consecutive_failures: int`、`last_error: str | None`。

### 6.4 节点（自建供应商）

| 方法与路径 | 请求 | 响应 | 审计 |
| --- | --- | --- | --- |
| `PATCH /providers/{pid}/endpoints/{eid}` | `EndpointUpdateIn { name?, base_url?, max_concurrency?, weight? }` | `EndpointOut` | `model_hub.endpoint.update` |
| `POST …/{eid}/disable`、`/enable` | — | `EndpointOut` | `model_hub.endpoint.disable` / `enable` |
| `POST …/{eid}/check` | — | `EndpointOut` | `model_hub.endpoint.check` |
| `DELETE …/{eid}` | — | 204 | `model_hub.endpoint.delete` |

- 健康检查：
  - 向 `{base_url}/models` 发一次 GET，走 `SafeHttpClient` 和自建网段白名单；
  - 写 `last_latency_ms`、`last_checked_at`、`last_error`（三列已存在，一直没有写入点）；
  - 失败把 `status` 置为 `unhealthy`，成功从 `unhealthy` 回到 `enabled`，不动 `disabled`。
- `routing/self_hosted.py`：没有 `enabled` 节点时退而用 `unhealthy` 的，不至于一次检查失败就整组不可用；`disabled` 的始终不用。
- `EndpointOut` 新增 `last_latency_ms`、`last_checked_at`、`last_error`。
- 定时健康检查这一轮不做。

### 6.5 模型

| 方法与路径 | 请求 | 响应 | 审计 |
| --- | --- | --- | --- |
| `GET /models/{model_id}` | — | `ModelOut` | — |
| `PATCH /models/{model_id}` | `ModelUpdateIn` | `ModelOut` | `model_hub.model.update` |
| `POST /models/{model_id}/disable`、`/enable` | — | `ModelOut` | `model_hub.model.disable` / `enable` |
| `DELETE /models/{model_id}` | — | 204 | `model_hub.model.delete` |
| `GET /models/{model_id}/references` | — | `ReferencesOut` | — |
| `POST /models/{model_id}/test`（已有） | — | `ConnectivityTestOut` | 新增 `model_hub.model.test` |

- `ModelUpdateIn` 可改：
  - `display_name, tier, capabilities, max_context_tokens, max_output_tokens`；
  - `ttft_timeout_seconds, total_timeout_seconds, default_params, pricing, rate_limits`；
  - `long_context_upgrade_model_id, vision_upgrade_model_id, protocol_override, api_options`；
  - 校验同新建（升级模型存在、类别对）。
- 被向量空间引用的模型，不能改 `default_params.dims`，返回 409 `MODEL_HUB_FIELD_LOCKED`：空间的维度是定死的。
- `ModelOut` 新增 `provider_name: str`（没有 `model.manage` 的人也能看到供应商名）和 `updated_at`。

### 6.6 路由

| 方法与路径 | 请求 | 响应 | 审计 |
| --- | --- | --- | --- |
| `GET /routes/{route_id}` | — | `ModelRouteOut` | — |
| `PATCH /routes/{route_id}` | `RouteUpdateIn { primary_model_id?, economy_model_id?, fallback_model_ids?, max_data_residency?, description? }` | `ModelRouteOut` | `model_hub.route.update` |
| `POST /routes/{route_id}/disable`、`/enable` | — | `ModelRouteOut` | `model_hub.route.disable` / `enable` |
| `DELETE /routes/{route_id}` | — | 204 | `model_hub.route.delete` |
| `GET /routes/{route_id}/references` | — | `ReferencesOut` | — |
| `POST /routes/{route_id}/test` | — | `RouteTestOut` | `model_hub.route.test` |

- 校验同新建：模型存在且类别一致，主模型不能是已停用的（400 `ROUTE_TARGET_MODEL_DISABLED`）。
- 路由测试走完整规划（允许备用），用来看「现在这个别名实际落到哪个模型」。
  - `RouteTestOut = ConnectivityTestOut` 加 `served_model_id`、`transition`；
  - 类别同模型测试；向量类路由已被 MH-B1 拒绝，不会出现。
- `ModelRouteOut` 新增 `description`、`updated_at`。

### 6.7 向量空间

| 方法与路径 | 变化 |
| --- | --- |
| `POST /embedding-spaces`（已有） | `dims` 改为可空，默认 `None`：为空时调 `probe_embedding_model` 不带维度，按实际返回的维度建（用途 `connectivity_test`）；探测失败照原错误返回；探到的维度超过类型上限返回 400，和现在手填超限一样 |
| `GET /embedding-spaces/{space_id}/references` | 新增，`ReferencesOut` |

### 6.8 引用检查

```python
# app/model_hub/admin/references.py，service.py 再导出给知识库用
@dataclass(frozen=True, slots=True)
class ReferenceQuery:
    model_ids: tuple[str, ...] = ()
    route_aliases: tuple[str, ...] = ()
    space_ids: tuple[int, ...] = ()

@dataclass(frozen=True, slots=True)
class ExternalReference:
    kind: str     # "knowledge_base" | "space_migration" | "config"
    id: str
    label: str
    field: str    # 如 "ocr_model_or_route"、"space_id"、"KNOWLEDGE_OCR_DEFAULT_ROUTE"
    target: str   # 被引用的模型 id、路由别名或空间 id

class ModelReferenceSource(Protocol):
    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]: ...

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]: ...   # 用量分组的 label：kind="kb" 时返回 {kb_id: 库名}

class ModelReferenceRegistry:
    def register(self, source: ModelReferenceSource) -> None: ...
    async def find_all(self, session: AsyncSession, query: ReferenceQuery) -> list[ExternalReference]: ...
    async def describe(self, session: AsyncSession, kind: str, ids: Sequence[str]) -> dict[str, str]: ...
```

- 模型中心自己算的引用：
  - 模型被路由引用：主模型、经济模型、备用链（JSONB 用 `?` 操作符）；
  - 模型被向量空间引用；
  - 模型被别的模型引用为长上下文升级或视觉升级。
- 知识库提供的引用（K-B1 写 `app/knowledge/model_refs.py`）：
  - 知识库的 `space_id`、`pending_space_id`、`previous_space_id`、`ocr_model_or_route`、`rerank_model_or_route`、`figure_model_or_route`，以及 `retrieval_defaults->>'query_model_or_route'`；
  - 进行中的 `kb_space_migration` 的新旧空间；
  - 配置 `KNOWLEDGE_OCR_DEFAULT_ROUTE`、`KNOWLEDGE_RERANK_DEFAULT_ROUTE`、`KNOWLEDGE_FIGURE_DEFAULT_ROUTE`。
- 装配：
  - `app/main.py` 的 `create_app` 里建 `application.state.model_references = ModelReferenceRegistry()`，紧跟 `register_knowledge_resources`；
  - 调 `register_model_references(application.state.model_references)`（知识库提供）；
  - `ModelHubDeps.from_app_state` 读它，传给 `ModelHubManagement` 和 `ModelHubUsage`。worker 不需要。
- 用同一个请求会话查：引用检查和删除在同一事务里。知识库保存设置的同时删模型，这种并发窗口不加锁；万一漏过去，调用时报 `MODEL_NOT_FOUND`。
- `ReferencesOut { items: list[ReferenceOut] }`，`ReferenceOut` 的字段同 `ExternalReference`。
  - `kind` 另有模型中心内部的 `route`、`embedding_space`、`model`；
  - 内部引用的 `label` 分别取别名、空间名、模型显示名。

### 6.9 错误码（新增）

| 码 | 状态 | 场景 |
| --- | --- | --- |
| `MODEL_HUB_RESOURCE_IN_USE` | 409 | 删除时有引用；detail 写「被 N 处引用」，前端另拉引用列表 |
| `MODEL_HUB_FIELD_LOCKED` | 409 | 改被空间引用的模型的 `dims` |
| `CREDENTIAL_NOT_FOUND`、`ENDPOINT_NOT_FOUND`、`ROUTE_NOT_FOUND` | 404 | 和已有的 `PROVIDER_NOT_FOUND`、`MODEL_NOT_FOUND`、`EMBEDDING_SPACE_NOT_FOUND` 同风格 |
| `ROUTE_TARGET_MODEL_DISABLED` | 400 | 路由的主模型是已停用的 |
| `CREDENTIAL_TEST_MODEL_MISMATCH` | 400 | 凭据单测指定的模型不属于这个供应商 |
| `MODEL_USAGE_RANGE_INVALID`、`MODEL_USAGE_RANGE_TOO_LARGE`、`MODEL_USAGE_TZ_INVALID` | 400 | 第 5 节 |

### 6.10 审计动作

新增：

- `model_hub.provider.update`、`model_hub.provider.disable`、`model_hub.provider.enable`、`model_hub.provider.delete`
- `model_hub.credential.update`、`model_hub.credential.disable`、`model_hub.credential.enable`、`model_hub.credential.rotate`、`model_hub.credential.test`、`model_hub.credential.delete`
- `model_hub.endpoint.update`、`model_hub.endpoint.disable`、`model_hub.endpoint.enable`、`model_hub.endpoint.check`、`model_hub.endpoint.delete`
- `model_hub.model.update`、`model_hub.model.disable`、`model_hub.model.enable`、`model_hub.model.delete`、`model_hub.model.test`
- `model_hub.route.update`、`model_hub.route.disable`、`model_hub.route.enable`、`model_hub.route.delete`、`model_hub.route.test`

前端 `components/audit/catalog.ts` 的 `model_hub` 组同步加上，`locales/audit` 补中英文。

## 7 页面

遵守 AGENTS.md 的界面规范。下面只写和规范相关的取舍。

### 7.1 用量页 `/models/usage`（`model.read`）

- 页头：标题「用量」。
- 筛选条（`FilterBar`，不加字段标签）：
  - 时间范围：日期范围选择，快捷项「今天」「近 7 天」「近 30 天」，默认近 7 天；
  - 供应商（只有 `model.manage` 才出现，因为供应商列表要 `manage`）、模型、用途、状态；占位文字写字段名。
- 读数行：调用次数、失败率、输入 Token、输出 Token、费用（元）、P95 延迟。只写指标名和数值。
- 趋势：
  - 按日柱状图，一次只画一个指标，指标在「调用次数 / 费用 / Token」之间切换。单序列，不出图例；
  - 不引图表库，用 SVG 写共享组件 `components/common/TrendChart.vue`（见第 11 节第 2 条）。
- 两张表，各有区块标题「汇总」「明细」（一页上有两张同类表，需要区分）。
  - 汇总表：
    - 上方是维度切换：模型、供应商、路由、用途、知识库、用户、凭据；后三项只在有 `model.manage` 时出现；
    - 列：名称、调用次数、失败率、输入 Token、输出 Token、费用、P95 延迟；
    - 点一行，就把这个维度的值加进筛选；
    - `key` 为空的行名称显示「未标注」；`label` 为空时显示 key，用户维度是本人时显示「我」。
  - 明细表（只有 `model.manage`）：
    - 用 `CursorTable` 和 `useCursorList`，计数在分页条「共 N 条」；
    - 列：时间、模型、用途、知识库、用户、Token（入 / 出）、费用、延迟、状态；
    - 状态用颜色加短词「成功」「失败」，失败时悬停显示错误码文案。
- 空态：「暂无调用」。

### 7.2 现有页面

- 模型列表：
  - 加两列「近 7 天调用」「近 7 天费用」，数据来自 `groups?group_by=model&since=<7 天前>`，页面上一次请求，前端按 `model_id` 合并；
  - 行操作：测试连通（已有）、编辑、停用 / 启用、删除；
  - 点名称打开 `ModelDrawer`：MH-F1 的只读内容，加上近 7 天读数、最近一次测试结果（本页会话内的，不落库）和引用列表（`manage`）。
- 供应商：
  - 行操作：编辑、停用 / 启用、删除；
  - 抽屉里：
    - 凭据表加两列「连续失败」「最近错误」（失败计数为 0 时显示「—」）；
    - 凭据的行操作：编辑、测试、换 Key、停用 / 启用、删除；
    - 节点的行操作：编辑、检查、停用 / 启用、删除；节点表加「延迟」「检查时间」两列，`last_error` 悬停在状态上。
- 路由：
  - 加「描述」列；
  - 行操作：测试、编辑、停用 / 启用、删除；
  - 测试结果用消息提示「实际使用 <模型>，耗时 N ms」。
- 向量空间：
  - 新建弹窗的维度改为可空，占位「自动探测」；
  - 行操作「引用」（`manage`），打开引用列表。
- 编辑弹窗复用 MH-F1 拆出的字段组件，不可改的字段只读展示。新增：
  - `ProviderEditDialog`、`CredentialEditDialog`、`CredentialRotateDialog`、`EndpointEditDialog`；
  - `ModelEditDialog`、`RouteEditDialog`（从 `RouteCreateDialog` 拆出 `RouteFields` 共用）；
  - 引用列表 `ReferenceList`。
- 单价字段旁一句就近提示：「只影响之后的调用」（涉及钱）。

### 7.3 确认框

| 操作 | 内容 |
| --- | --- |
| 停用模型 | 先拉引用。有引用时：「N 个知识库、M 条路由在用。停用后路由会跳过它，直接选用它的知识库调用会失败。」并列出引用 |
| 停用供应商 | 「名下 N 个模型都将不能调用。」 |
| 停用凭据 | 「不再使用这把 Key。」它是这个供应商唯一正常的凭据时追加「供应商下的模型都将调用失败。」 |
| 停用路由 | 先拉引用：「N 个知识库在用，停用后它们的调用会失败。」 |
| 删除（各资源） | 先拉引用。有引用时不给确认按钮，只列引用；没有引用时：「删除后不能恢复。」供应商追加「同时删除 N 把凭据、M 个节点。」 |
| 换 Key | 「保存后立即改用新 Key。」 |
| 修改路由（弹窗内就近） | 有引用时在主模型选择旁：「N 个知识库会改用新模型。」 |

### 7.4 文案与路由

- `locales/modelUsage/`（新命名空间，归 MH-F2），`locales/models/` 归 MH-F3，`locales/audit/` 和菜单文案归主控。
- 路由 `/models/usage`，`perm: 'model.read'`，菜单 `menus.modelUsage`，排在「模型」组最后；`router/routes.test.ts` 补权限断言。

## 8 代码放哪

### 8.1 后端

```text
app/model_hub/
  api/                    # 新子路由包；router.py 只负责汇总
    deps.py               # provide_model_hub_service（由 router.get_model_hub_service 搬来并修掉违规）
    usage.py  providers.py  models.py  routes.py  spaces.py
  admin/                  # 管理面子门面；admin_service.py 不再加新函数
    management.py  usage.py  references.py  connectivity.py  health.py
  schemas/                # 由 schemas.py 改成包：__init__.py 原样保留现有内容并继续导出
    usage.py  manage.py
  usage_repo.py           # SqlAlchemyUsageQueryStore
  manage_repo.py          # SqlAlchemyManageStore
  usage_recorder.py       # UsageFailureRecorder
  domain/usage.py         # UsageQuery 等纯数据类
```

- **依赖函数**：`router.get_model_hub_service` 在基线里有 `magic-number` 和 `query-writes` 两条。搬到 `api/deps.py` 时：
  - 改名 `provide_model_hub_service`（不以 `get_` 开头），503 提成常量；
  - `router.py` 以原名再导出：`get_model_hub_service = provide_model_hub_service`。
  - 这样测试的 `dependency_overrides` 不用改；基线里那两条变成多余的计数，由维护者跑 `--update-baseline` 收缩。
- **不搬旧函数**：搬到新文件的函数，基线违规会变成新键、被钩子拦下。所以除上面这一个，只在新文件里写新代码。
  - 现有函数要改的（如 `create_embedding_space` 的维度探测、各 `list_*` 填新字段），原地改。
- **import-linter**：改 `backend/pyproject.toml` 的分层契约（这个文件不在受保护名单里）：

  ```text
  "router | tasks",
  "api",
  "service",
  "admin",
  "admin_service",
  "gateway | doc_jobs | repo | credential_checks | usage_repo | manage_repo | usage_recorder",
  "execution",
  ...（其余不变）
  ```

  同时把 `api`、`admin`、`usage_repo`、`manage_repo`、`usage_recorder` 加进「严禁绕过 model_hub.service」契约的禁止列表。知识库从 `app.model_hub.service` 导入 `ModelReferenceSource` 等再导出的名字。
- **门面**：`ModelHubService` 加两个属性 `management`、`usage`，不再为每个管理操作写转发方法。`service.py` 现在 440 行。

### 8.2 前端

```text
frontend/apps/admin/src/
  api/modelHub.ts          # 追加管理接口
  api/modelHubUsage.ts     # 新：用量接口
  views/models/usage/      # 新：UsageView.vue、UsageFilters.vue、UsageReadouts.vue、UsageGroupTable.vue、UsageRecordTable.vue
  components/common/TrendChart.vue
  views/models/…           # 编辑弹窗、行操作、ReferenceList、useModelUsage7d.ts
```

- `ModelCreateDialog.vue` 已有 349 行，新字段由 MH-F1 拆出去。编辑弹窗不要在它上面加分支，另起文件，复用字段组件。

## 9 文件归属

| 归属 | 文件 |
| --- | --- |
| 主控（骨架） | `domain/enums.py`（`UsagePurpose`）、`domain/ir.py`、`domain/ports.py`（新字段与两个新端口的签名）、`domain/usage.py`；`tables.py`；迁移 0008；`schemas/` 包（改包、`usage.py`、`manage.py`、各 Out 的新字段）；`api/` 包（`deps.py` 和各文件的路由占位，函数体调门面，门面方法先抛 `NotImplementedError`）；`router.py` 汇总；`admin/__init__.py` 与各文件的类和方法签名；`service.py` 的 `management`、`usage` 属性和 `ModelHubDeps` 装配；`admin/references.py` 的数据类与注册表；`app/main.py` 装配与 `app/knowledge/model_refs.py` 的空实现；`backend/pyproject.toml`；`make gen-api`；前端 `api/modelHub.ts`、`api/modelHubUsage.ts`、`router/routes.ts` 与测试、菜单文案、`components/audit/catalog.ts` 与 `locales/audit`、`views/models/usage/UsageView.vue` 占位 |
| MH-B2 计量记录 | `usage_recorder.py`；`execution.py`（只改 `record_usage_and_span`、`handle_cred_error`）；`domain/exceptions.py`（`attempt`）；`gateway.py`（探针计量、部分缓存命中、探针的凭据透传）；`doc_jobs.py`（新字段进终态行）；`service.py`（运行期方法外包 guard）；`core/telemetry.py`（调用计数指标）。测试：`tests/unit/test_model_hub_usage_recorder.py`、`tests/integration/test_model_hub_usage_attribution_pg.py` |
| MH-B3 用量查询 | `usage_repo.py`、`admin/usage.py`、`api/usage.py` 的函数体、`schemas/usage.py` 的细节调整（要重跑 gen-api 的写进报告）。测试：`tests/integration/test_model_hub_usage_query_pg.py`、`tests/security/test_model_hub_usage_guards.py` |
| MH-B4 管理接口 | `manage_repo.py`；`admin/management.py`、`admin/references.py`（内部引用的计算）、`admin/connectivity.py`（凭据单测、路由测试）、`admin/health.py`；`api/providers.py`、`api/models.py`、`api/routes.py`、`api/spaces.py` 的函数体；`admin_service.py`（只原地改：`list_*` 填新字段、向量空间探测维度、`model.test` 审计）；`routing/self_hosted.py`。测试：`tests/integration/test_model_hub_manage_pg.py`、`tests/security/test_model_hub_manage_guards.py`、`tests/unit/test_model_hub_references.py` |
| MH-F2 用量页 | `views/models/usage/**`、`components/common/TrendChart.vue`（含测试）、`locales/modelUsage/**` |
| MH-F3 管理页面 | `views/models/**`（`usage/` 除外）、`locales/models/**` |
| K-B1（知识库线） | 第 3.3 节的调用点、`app/knowledge/model_refs.py`、知识库的本库花费接口 |

- MH-B4 的凭据单测依赖 MH-B2 的透传参数，放在 MH-B4 的最后做。
- `make gen-api` 只由主控跑。代理改了 schema 写进报告，主控合并时统一生成。
- 所有代理：只跑自己改动相关的测试和检查，不跑全量；mypy 用各自的 `--cache-dir`；不做 git 操作。

## 10 验收

| # | 条目 | 测试 |
| --- | --- | --- |
| 1 | 迁移 0008 升降级可用，ORM 与迁移一致 | `test_model_hub_usage_migration_pg.py`（扩展） |
| 2 | 知识库入库、OCR、图片理解、命中测试的调用都带 `kb_id`、`purpose`，入库类还带 `document_id`；`requested_target` 记的是别名而不是解析后的模型 | `test_model_hub_usage_attribution_pg.py`；K-B1 在知识库的流水线集成测试里断言 |
| 3 | 主模型失败、备用成功时记一行成功（`transition` 为降级）；全部失败时记一行 `status=error`，带最后一次尝试的模型和错误码；路由不存在时也记一行，模型为空；请求回滚后失败行还在 | `test_model_hub_usage_recorder.py`、`test_model_hub_usage_attribution_pg.py` |
| 4 | 查询向量全部命中缓存时不记行，部分命中时 `usage_metrics.cache_hits` 正确 | `test_model_hub_usage_attribution_pg.py` |
| 5 | summary、groups、trend、records 的数字和手工插入的流水一致；空桶补 0；时区分桶正确；`others` 合并正确；超范围、非法时区返回对应错误码 | `test_model_hub_usage_query_pg.py` |
| 6 | 只有 `model.read` 的人：按模型分组可以；按知识库、用户、凭据分组，带这几种筛选，或查明细，都是 403 并记拒绝审计 | `test_model_hub_usage_guards.py` |
| 7 | 各管理接口的修改、停用、启用、删除生效，写审计，目录缓存失效（改完立刻调用，看到的是新配置） | `test_model_hub_manage_pg.py` |
| 8 | 模型被路由备用链、向量空间、升级关系、知识库设置、配置默认路由引用时，删除返回 409，引用接口列全；没有引用时删除成功 | `test_model_hub_references.py`（替身）、`test_model_hub_manage_pg.py`（真实知识库行） |
| 9 | 凭据被判无效后，「启用」能恢复；换 Key 后状态正常、前缀更新、Key 池冷却清掉；凭据单测用的确实是这把凭据 | `test_model_hub_manage_pg.py` |
| 10 | 节点检查失败后置为 `unhealthy`，规划时被跳过；整组都 `unhealthy` 时仍能用；检查恢复后回到 `enabled` | `test_model_hub_manage_pg.py` |
| 11 | 向量空间不填维度时，按探针结果建；超过类型上限时拒绝 | `test_model_hub_manage_pg.py` |
| 12 | 新接口全部挂了守卫，路由覆盖测试通过 | `tests/security/test_iam_route_coverage.py`、`test_model_hub_manage_guards.py` |
| 13 | 用量页：权限分支（有、无 `model.manage` 时维度和明细出不出现）、筛选联动、表格列（`probeTableColumns`）、错误码文案；`TrendChart` 渲染与空态 | `views/models/usage/*.test.ts`、`components/common/TrendChart.test.ts` |
| 14 | 管理页面：各行操作的权限分支；确认框在有引用时不给删、列出引用；编辑弹窗只提交改过的字段；模型列表「近 7 天」两列合并正确 | `views/models/**/*.test.ts` |
| 15 | 中英文 i18n 键一致，审计目录覆盖全部新动作 | `plugins/i18n.test.ts`、`components/audit/catalog.test.ts` |

## 11 待定与已定

1. **用量权限**（已定，2026-12-21）：按第 5.3 节，按知识库、用户、凭据分组和明细都要 `model.manage`，这一轮不做「本人只要 `model.read`」的例外。普通成员看自己的用量，等前台有个人中心时再做。
2. **图表**（已定）：不引依赖，自写 SVG 组件 `TrendChart.vue`，支持两种画法：单序列柱状（用量页），多序列折线加图例（知识库评测趋势，Recall@5 和 MRR 两条线，见 knowledge-admin-v2.md 第 5.6 节）。归 MH-F2。以后要缩放、联动，再评估 ECharts。
3. **用户名**（已定，2026-12-22 接上）：IAM 的按 id 批量查名接口由知识库线做（见 knowledge-admin-v2.md）。用量分组和明细里本人显示「我」，其余由前端 `useUserNames` 批量查名（`useUsageLabels` 的 `trackUsers` 登记本页的 id），查不到时显示 id；后端 `label` 不填用户名。明细的知识库列显示 `kb_name`，库已删除时退回 id。
4. **日汇总表**（推后）：流水量上来后（比如超过千万行，或汇总接口 P95 超过 1 秒），按（日、模型、供应商、凭据、知识库、用途、用户、状态）建汇总表，由 beat 任务滚动生成。
5. **定时健康检查**（推后）：自建节点这一轮只有手动检查。要不要加 beat 定时检查、间隔多少，看自建部署的规模再定。

## 12 实现记录

### 12.1 后端骨架（阶段 A）

和前面各节不一致的地方，以这里为准：

- **引用的数据类放在领域层**：`ReferenceQuery`、`ExternalReference`、`ReferenceKind` 放在 `domain/references.py`，因为 `domain/ports.py` 的管理端口要用，领域层不能反向 import `admin/`。`admin/references.py` 只放 `ModelReferenceSource` 端口和 `ModelReferenceRegistry`（已实现），并再导出这三个名字；`service.py` 一并再导出给知识库。
- **操作人**：`ModelHubManagement` 的写方法收 `actor: Actor`（`admin/management.py`），不再分开传 `actor_id`、`client_ip`；路由里用 `api/deps.actor_of(principal)` 构造。
- **子门面装配**：`ModelHubService.__init__` 再加参数会超过 8 个（PLR0913），改为构造后调 `service.attach(ManagementWiring(...))`。`ManagementWiring`、`CoreDeps`、`build_subfacades` 放在 `admin/wiring.py`。`service.py` 现在 494 行，只剩 6 行余量。
- **管理端口多了 5 个读方法**：`load_credential_health`、`load_endpoint_health`、`load_model_meta`、`load_route_meta`、`load_route`。快照里没有连续失败次数、最近错误、节点健康、描述、更新时间这些字段，填 Out 的新字段要从这里读。
- **缓存失效**：`manage_repo` 和 `repo` 同层、不能互相 import，`CatalogSnapshotCache` 经 `domain/ports.CatalogInvalidator` 端口传进 `SqlAlchemyManageStore`。
- **`usage_recorder.py` 先放了签名**：import-linter 要求契约里列出的模块都存在。它还没有接到任何地方。
- **向量空间维度**：`EmbeddingSpaceCreateIn.dims` 暂时不改为可空，因为 `admin_service.create_embedding_space` 归 MH-B1，现在改会把 `None` 写进库。由 MH-B4 和探测维度一起改。
- **新路由**：35 个，函数体调子门面，子门面方法目前抛 `NotImplementedError`（调用返回 500）。`usage_query_from`（`admin/usage.py`）也是占位，由 MH-B3 实现。
- **基线**：`router.get_model_hub_service` 已搬到 `api/deps.provide_model_hub_service`。基线里 `router.py` 的两条（`magic-number`、`query-writes`）已经多余，可以由维护者跑 `--update-baseline` 收缩。

### 12.2 计量记录（MH-B2）

- **失败计量走网关代理**：`usage_recorder.MeteredGateway` 包住运行期方法，`ModelHubService.__init__` 里 `self._gateway = MeteredGateway(gateway, store)`，`service.py` 只改了 3 行。`poll_*`、`issue_realtime_ticket` 原样转发、不记。
- **只记一行**：
  - 网关的成功行是返回前的最后一步，抛错就说明没有成功行；
  - 流式见过终止项（`stream.end`、`is_final`）后再出错不记，调用方提前停下（`GeneratorExit`）不记；
  - 同一个异常对象穿过多层 guard 时，用模块级 `WeakSet` 只记第一次。
- **失败记在哪个模型上**：`ModelGatewayError.attempt`（`domain/exceptions.FailedAttempt`），由 `handle_cred_error` 写入，重试时覆盖成最后一次。所有 Key 都在冷却、选出候选之前就失败时，没有 `attempt`，模型和供应商两列为空。
- **指标**：`core/telemetry.record_llm_call` 计 `ap_llm_calls_total{provider, model, status}`，成功、失败都计；Token 只计成功的。
- **凭据透传**：`gateway.pin_credential(credential_id)`（ContextVar），和 `execution.pin_channel` 一起用。对话、重排、审核、语音识别、OCR、向量探针都会透传；语音合成走 `execute_guarded_stream`，不支持指定凭据。
- **向量探针**：`probe_embedding_model` 加了参数 `attribution`，成功后记一行；不传时用途记为 `connectivity_test`。
- **OCR 作业句柄**（主控补）：`DocumentParseJobHandle` 加了 `requested_target`；`dump`/`load` 带上 `kb_id`、`document_id`、`purpose`。旧句柄缺这些字段照常能读，读到不认识的用途按未标注处理。终态行的 `requested_target` 记提交时的原样目标。测试在 `tests/unit/test_model_hub_job_handle.py`。
- **已知缺口**：
  - 连通测试用的是原始网关，失败不经代理，由 MH-B4 在 `admin/connectivity.py` 里自己用 `UsageFailureRecorder`；
  - 向量化分多批、部分批次失败时，已成功的批次上游已经计费，但不记行（原有行为）；
  - 失败行的 `transition_reason` 留空。

### 12.3 用量查询（MH-B3）

- **分组**：在 CTE 里用 `row_number()` 排名（费用降序、调用数降序、key 升序），超出 `limit` 的行归进 bucket 为 NULL 的一组作为 `others`，`others` 的分位数在原始行上算。空字符串和 NULL 都算「未标注」。按路由分组时只计 `requested_target LIKE '@%'` 的行，其余行既不计也不进 `others`。
- **趋势**：用 PostgreSQL 的三参数 `date_trunc(field, created_at, tz)`；空桶在 Python 里按时区补 0。时区用 `zoneinfo` 校验，Python 认识而 PostgreSQL 不认识的极少数时区会报 500。
- **失败数**：`failed_calls` 按 `status <> 'ok'` 计，调用数 = 成功 + 失败。
- **名称**：`UsageQueryStore.describe(group_by, keys)` 每次一条 `IN` 查询；路由的名称就是 key；知识库名走注册表 `describe(session, "kb", ids)`。明细带 `model_label`、`provider_name`、`kb_name`，一页各批量取一次。
- **权限**：路由挂 `model.read`，函数里用 `Principal.has("model.manage")` 二次判断，不够时 `record_denial` 后返回 403 `PERMISSION_DENIED`；判断在范围校验之前。
- `admin/usage.py` 导出 `check_usage_range`，知识库的本库花费接口可以复用。

### 12.4 管理接口（MH-B4）

- **拆文件**：`admin/` 下按 500 行上限拆成 `management.py`（模型、路由、向量空间）、`provider_ops.py`（供应商、凭据、节点）、`manage_base.py`、`updates.py`（PATCH 转列与同口径校验）、`errors.py`、`connectivity.py`、`health.py`。
- **PATCH**：非空列显式传 null 当作不改；没有实际变化不写库、不写审计。
- **新错误码**：除第 6.9 节外，多一个 `MODEL_SPACE_DIMS_UNSUPPORTED`（400，探测到的维度不在 32 到类型上限之间）。
- **列表的新字段**：`ModelHubAdminService` 在 `audit_session` 是 `AsyncSession` 时自建一个 `SqlAlchemyManageStore` 读连续失败、节点健康、描述、更新时间等字段，没改 `service.py`。
- **凭据**：
  - 「启用」用 `ModelHubManageStore.reset_credential_status`（请求事务内，会把停用的也恢复）；
  - 执行内核成功后复位用 `ModelCatalogStore.reset_credential_status`（独立事务，跳过停用的）。主控合并时加了这个端口方法，去掉了以前「传 enabled 就是复位」的约定；
  - 单测用 `pin_channel` 加 `pin_credential`，调完核对实际用的凭据；语音合成返回 ok=false；文档解析、语音识别、生图只验鉴权；
  - 换 Key 后 OAuth2 令牌缓存：主控把缓存键改成 `sha256(token_url:client_id:client_secret)`，只换 secret 时也换键（百度 AIP 的键本来就含 AK、SK）。
- **节点健康检查**：带第一把可用凭据的鉴权头和自定义请求头，2xx 算健康；失败时 `last_error` 记成 `HTTP 503`、`[错误码] 标题` 或异常类名。没有任何可用节点时回退到供应商的 `base_url`。
- **路由测试**：调一次就计费的类别按规划取第一个候选、只换令牌；停用等 `AppError` 按 ok=false 返回。
- **「测试连通」的审计操作人**：主控把 `router.py` 的接口改成取 `ManagerDep`，传 `actor_id`、`client_ip`。
- `service.py` 现在 499 行，已到上限，再加门面方法要先拆。

### 12.5 前端（MH-F2、MH-F3）

- **用量页**：只选一天（如「今天」）时趋势按小时出柱子，其余按日；`tz` 传浏览器时区。没有下拉的维度（路由、知识库、用户、凭据）点汇总行后显示成可关闭的标签，如「路由：@chat」（值可能是 id 或「未标注」，单看不知道是哪一项）。读数和趋势一起加载，失败只提示一次；汇总、明细的失败显示在表格里。
- **`TrendChart`**：`components/common/TrendChart.vue`，类型在 `trendChart.ts`，已从 `components/common/index.ts` 导出。属性：`labels`、`series`、`kind`（bar/line）、`format`、`formatTick`、`titles`、`emptyText`；只有一条序列时不出图例，null 处断开。
- **管理页面**：
  - 停用、删除走 `shared/ActionConfirmDialog.vue`：先拉引用，删除有引用时只留「关闭」，确认后收到 409 再拉一次引用；
  - 「启用」直接执行，不确认；凭据不是「正常」时按钮就是「启用」，同时负责恢复；
  - 编辑弹窗经 `shared/patch.ts` 的 `changedFields` 只提交改过的字段；不能改的字段用禁用的控件展示；
  - 换 Key 的后果写在弹窗里保存按钮上方，不再另弹确认；
  - 近 7 天两列：没出现在用量里的模型，`others` 为空时显示 0，否则显示「—」。
