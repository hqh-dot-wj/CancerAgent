# 知识库与混合检索 v1 实现设计

原理与选型见 [docs/architecture.md](../architecture.md)：第 8.3–8.5 节、第 9.1、9.2、9.7 节，以及 ADR-03 到 ADR-06。

图片理解与解析质量（待实施）见 [knowledge-figures-v1.md](knowledge-figures-v1.md)。

本文是实现的唯一依据。多个 agent 并行开发时，接口、规则、文件归属都以本文为准；和架构文档不一致的地方也以本文为准，差异列在第 15 节。

## 0 已定决策

| 问题 | 决定 |
| --- | --- |
| 本期范围 | 只做后端：入库、检索、换向量模型、命中测试和评测接口。后台页面下期做 |
| 文档外发 | 允许，由知识库开关 `allow_external_parse` 控制。新建知识库时开关取配置 `KNOWLEDGE_DEFAULT_ALLOW_EXTERNAL_PARSE`，默认关。关着时，OCR 请求带 `max_data_residency=internal`，云端供应商由网关拒绝。开关只管解析；向量化和重排发到哪里，由所选模型的驻留级别决定：知识库自己发起的 embed、rerank（入库、回填、命中测试、评测）一律带 `max_data_residency=overseas`（`retrieval.knowledge_attribution()`），运行时代表对话检索时传对话自己的归因 |
| OCR | 首批接百度智能云文档解析：主用 PaddleOCR-VL 1.8（`paddle-vl-parser`），备用 Unlimited-OCR-2（`unlimited-ocr-parser`），两者配成一个路由别名，共用一个异步驱动。本地重引擎走同一套作业接口，本期只留协议位 |
| 解析模式 | 知识库级 `parse_mode`，三选一：<br>`auto`（默认）：PDF 逐页判断，扫描页走 OCR；<br>`local`：从不调 OCR；<br>`ocr`：PDF 和图片整份走 OCR |
| 模块边界 | import-linter 里三条「不许绕过 service」的契约，已放开间接依赖；分层契约仍然严格 |
| 任务编排 | 不用 chain / chord。数据库是唯一的事实来源，每个阶段都是：认领租约 → 干活 → 凭租约提交 → 投递下一步。beat 定时巡检，补投丢失的任务 |
| 换向量模型 | 写集合不变式：从迁移开始到旧空间退役，新旧两个空间都写。切换是一条带完整性条件的 UPDATE |
| 分词 | 在应用层：jieba 全局只有一个实例，外加每个知识库自己的术语前缀树。tsvector、tsquery 在应用里拼成字面量 |
| 重排 | 走网关 `rerank`，失败时退回 RRF 的顺序。阈值 `rerank_threshold` 随所选的重排模型而定，在知识库默认值或单次调用里设置，平台不设默认值 |
| 模型使用授权 | M2.1 起检查：新建、修改知识库时选的 OCR、重排、图片理解、查询改写模型，发起换模型时目标空间的模型，都要有「使用」授权，否则 403 `PERMISSION_DENIED`（`app/knowledge/model_access.py`，规则见 iam-v1.md 第 2.9 节） |

## 1 代码结构与归属

标「骨架」的文件由主控先写。其余文件每个只属于一个 agent，**只能改自己名下的文件**。需要改别人的文件（包括骨架）时不要动手，在最终报告里写明要改什么、为什么。

骨架里已经为各 agent 放好了占位文件：`api/*.py` 里是空路由，`*/tasks.py` 里只有说明。拿到后直接填写即可。

### 1.1 后端 `backend/`

| 文件 | 归属 | 内容 |
| --- | --- | --- |
| `pyproject.toml`、`uv.lock` | 骨架 | 解析依赖、import-linter 契约 |
| `app/core/config.py` | 骨架 | `knowledge_*` 配置（第 14 节） |
| `app/core/storage.py` | 骨架 | `presign_post`、`head_object`、`delete_prefix`，以及知识库的对象键函数 |
| `app/core/worker_runtime.py` | 骨架 | worker 进程常驻的事件循环和共享资源；`register_task` |
| `app/model_hub/service.py`、`schemas.py`、`domain/{enums,multimodal_ir}.py` | 骨架 | `get_embedding_space`、`ModelHubDeps`、`build_model_hub_service`；向量空间维度校验；文档解析作业的结构和门面方法 |
| `app/knowledge/tables.py` | 骨架 | ORM 表 |
| `migrations/versions/20261221_0003_knowledge.py` | 骨架 | 建表、`btree_gin` 扩展 |
| `app/knowledge/{enums,errors,ports,deps,runtime,resources,router,tasks,task_names}.py` | 骨架 | 状态枚举；错误构造；端口协议；接口依赖；worker 上下文；IAM 资源解析器；路由汇总（`KNOWLEDGE_API_PREFIX`）；任务注册入口；任务名常量 |
| `app/knowledge/{counts,file_types}.py` | 集成（主控） | 知识库统计列的刷新（接口和 worker 共用）；上传接口用的扩展名表（不 import 解析插件） |
| `app/knowledge/schemas/common.py` | 骨架 | 策略模型、枚举 |
| `app/knowledge/text/` | 骨架 | 规范化、分析器、词位字面量、术语树、停用词、`embed_text` |
| `app/knowledge/vectors/` | 骨架 | 空间布局、分区 DDL、向量字面量、批量写入、缺失查询、批量删除 |
| `app/knowledge/spaces/write_set.py` | 骨架 | 写集合 |
| `app/knowledge/ingest/parsing/{ir,registry,limits,planner}.py`、`parsing/plugins/text.py` | 骨架 | 块结构、插件协议与注册表、限制、解析计划、纯文本插件 |
| `app/knowledge/ingest/parsing/plugins/{markdown,html,docx,xlsx,pptx,pdf,image}.py`、`parsing/ooxml.py`；`parsing/plugins/__init__.py` 里追加注册行 | K1 解析 | 本地插件、OOXML 安全检查、PDF 逐页探测与子 PDF |
| `app/knowledge/ingest/{cleaning,chunking,stages,parse_stage,chunk_stage,embedding,finalize,purge,reconcile,tasks}.py` | K2a 入库流水线 | 清洗、分块、阶段推进、各阶段执行、清理、巡检、任务（含 `retokenize_knowledge_base`） |
| `app/knowledge/{bases_service,documents_service,terms_service}.py`、`schemas/{bases,documents,terms}.py`、`api/{bases,documents,terms}.py` | K2b 入库接口 | 知识库、文档、术语的服务与接口。和 K2a 只通过表状态（第 6.1、6.4 节）和 `task_names` 里的任务名衔接，不 import 对方代码 |
| `app/knowledge/retrieval/`、`app/knowledge/eval_service.py`、`schemas/{retrieval,eval}.py`、`api/{retrieval,eval}.py` | K3 检索 | 检索、命中测试、评测集与评测 |
| `app/knowledge/spaces/{state,transitions,service,backfill,maintenance,verify,tasks}.py`、`schemas/spaces.py`、`api/spaces.py` | K4 换模型 | 迁移状态机、回填、校验、切换、回滚、退役、取消 |
| `app/model_hub/adapters/baidu_doc_parse.py`、`adapters/auth.py` 的百度令牌、`adapters/registry.py` 的作业驱动、`app/model_hub/doc_jobs.py`、`catalog/presets.py` 的百度预设 | M1 模型中心 | 百度文档解析的异步驱动和作业编排 |
| `app/knowledge/ingest/{ocr_stage,ocr_tasks,ocr_merge,ocr_state,ocr_gateway,ocr_lease}.py` | K5 OCR（第二批） | OCR 主流程与任务；拆作业与合并（纯函数）；`ocr_jobs` 读写；网关调用与错误分类；凭租约写回与等待轮询 |
| `app/knowledge/figure_settings.py`、`ingest/{figure_stage,figure_store,figure_tasks,ocr_figures}.py`、`ingest/figures/{context,crops,images,insert,outcome,plan,prompt,state}.py`、`ingest/parsing/figures.py` | 图片理解（F1–F4） | 知识库图片理解设置的校验；figure 阶段主流程；解析、OCR 阶段存图与下一阶段的判断；任务注册；OCR 合并时裁图、放 FIGURE 块；送模型的上下文；OCR 页上图片区域的记录与裁剪；送模型前的图片处理；FIGURE 块换成描述；单张调用的结果与错误分类；轮次、批次与汇总；提示词、请求与输出解析；`figures.json` 的格式；图片的本地判断、计数与登记 |
| `app/knowledge/{paragraphs_service,paragraph_questions,paragraph_chunks}.py`、`api/paragraphs.py`、`schemas/paragraphs.py`、`api/sources.py`、`schemas/sources.py`、`ingest/parsing/plugins/csv_table.py` | v2 | 段落的在线增、改、启停、删；关联问题的列出、绑定、生成、删除；两者共用的分块构造、多空间向量化与加锁；段落与关联问题的接口和模型；多源导入（FAQ、网页）的接口和模型；CSV、TSV 插件 |
| `app/knowledge/retrieval/{neighbors,query_rewrite}.py`、`{eval_synthesize,missed_service}.py`、`schemas/{eval_v2,missed}.py`、`api/missed.py`、`migrations/versions/20261221_0007_knowledge_v2.py` | v2 | 邻段补全；查询改写与子问题拆解；合成候选评测集与批量建用例；零命中与低分问题回流池；合成评测与回流池的模型；回流池接口；v2 的表结构迁移 |
| `app/knowledge/{paging,dispatch,paragraphs_query,model_refs}.py`、`sources_{common,faq,web}.py`、`retrieval/assemble.py` | K-B1 | 列表共用的游标分页与名称匹配；提交之后按名投递任务，投递失败由巡检补投；文档段落列表；知识库对模型、路由、向量空间的引用，模型中心删除或停用前查；多源导入共用的查重与插入、FAQ 直导、网页导入与刷新（原 `sources_service.py` 拆成这三个，已删）；检索结果组装：按段落去重、取前 top_n、按 token 预算截断 |
| `app/knowledge/{documents_query,documents_batch,documents_files,stats_service}.py`、`api/{stats,documents_admin}.py`、`schemas/{stats,documents_admin}.py`、`ingest/{manual_edits,report_update,stage_timings}.py` | K-B2 | 文档列表筛选与详情读数；文档批量启停、删除、改标签和有效期；原文件下载链接与分块列表；本库花费与文档标签统计；读数接口、文档管理接口（批量、下载、分块列表）及各自的模型；重建时继承手工改段、补段、删段；按键合并 `parse_report`，告警按码替换；各阶段时间的纯计算 |
| `app/knowledge/retrieval/trace_build.py`、`spaces/progress.py` | K-B3 | 执行详情的组装与候选去向判定；换模型进度：速率、预计剩余、回填花费 |
| `app/knowledge/ingest/{version_rows,packing,boilerplate}.py`、`ingest/parsing/numbered_headings.py` | K-Q2 | 分块阶段的纯计算：清洗、插回图片描述、分段、套手改、分块，得出一个版本的段落行和分块行；句子切分、装箱、表格按行切（分段和分块共用）；公众号样板文字的整行识别；PDF 文本层的编号标题与层级 |
| `app/main.py`、`worker/`、`tests/integration/conftest.py`、`tests/helpers/knowledge_*.py`、`deploy/`、`docs/architecture.md`、`docs/api/openapi.json` | 主控集成 | 装配、队列、夹具、测试替身、文档 |

图片理解的模块详见 [knowledge-figures-v1.md](knowledge-figures-v1.md) 第 10 节，v2 的模块详见 [knowledge-v2.md](knowledge-v2.md) 第 3 节，K-B1、K-B2、K-B3、K-Q2 的分工见 [knowledge-admin-v2.md](knowledge-admin-v2.md) 第 8、12 节。

测试文件以 `tests/{unit,security,integration,contract}/test_knowledge_<领域>_*.py` 命名，归属同上：

| 领域 | 归属 |
| --- | --- |
| parsing | K1 |
| ingest | K2a |
| bases、documents、terms | K2b |
| retrieval、eval | K3 |
| spaces | K4 |

M1 的测试用 `tests/{contract,unit}/test_model_hub_doc_jobs_*.py`。测试替身放 `tests/helpers/`，文件名带自己的领域前缀。`test_knowledge_skeleton_*.py` 和 `test_knowledge_migration_pg.py` 属于骨架。

### 1.2 包内依赖

- `text/`、`vectors/`、`ingest/parsing/` 不 import 本包的 `api`、`*_service`、`retrieval`、`spaces`（`spaces/write_set.py` 除外）。
- `retrieval/` 只读：不 import `ingest`、`spaces`（`write_set` 除外）、`*_service`。运行时（runtime）只经由 `app.knowledge.retrieval` 调用知识库，契约已经写在 `pyproject.toml` 里。
- 调模型一律经过 `ports.ModelHubPort`。它的实现是 `app.model_hub.service.ModelHubService`，测试里用替身。
- 对象存储、任务队列同样只经由 `ports.ObjectStorage`、`ports.TaskQueue`：
  - `ObjectStorage.get_bytes` 在对象不存在时抛 `app.core.storage.ObjectNotFoundError`，其余异常按存储暂时不可用处理；
  - `TaskQueue.send(name, args, *, countdown=None)` 是 async，返回是否投递成功，失败时自己记日志、不抛错，漏投由巡检补上。任务名一律用 `task_names.py` 里的常量。
- 接口依赖在 `deps.py`：`ModelHubPortDep`、`ObjectStorageDep`、`TaskQueueDep`、`KnowledgeSettingsDep`。worker 里用 `runtime.run_knowledge_task` 包任务函数，拿到 `KnowledgeWorkerContext`（session_factory、storage、queue、`model_hub(session)`）。
- `schemas/__init__.py` 只转出 `schemas/common.py`；各组自己的 schemas 从子模块直接 import，不改 `__init__`。

### 1.3 第二轮：技术债修复的归属

| 代号 | 文件 | 内容 |
| --- | --- | --- |
| T1 并发 | `app/model_hub/repo.py`（`SqlAlchemyModelHubRepository`）、`app/knowledge/retrieval/service.py`、`retrieval/evaluation.py` 的说明；测试 `tests/unit/test_model_hub_repo_concurrency.py`、`tests/integration/test_model_hub_repo_concurrency_pg.py`、`tests/integration/test_knowledge_retrieval_concurrency_pg.py` | 模型中心仓储串行用会话（第 8.2 节）；去掉检索服务的模型中心锁 |
| T2 冷却 | `app/model_hub/routing/key_pool.py`、`execution.py`（`handle_cred_error` 及其调用处）、`domain/exceptions.py`、`adapters/baidu_doc_parse.py` 的错误映射，以及这些调用点所在的 `gateway.py`、`doc_jobs.py` 的最小改动；测试 `tests/unit/test_model_hub_cooldown_scope.py` | 按（凭据，模型）冷却（第 4.5 节） |
| T3 异步评测 | `app/knowledge/tables.py` 里新增的 `EvalRunTable`、`migrations/versions/20261221_0005_eval_runs.py`、`app/knowledge/{eval_service,eval_runs,eval_tasks}.py`、`schemas/eval.py`、`api/eval.py`、`errors.py` 与 `task_names.py` 的追加、`tasks.py` 的注册行、`worker/beat_schedule.py` 的一条 beat；测试 `tests/{unit,integration}/test_knowledge_eval_*.py` | 评测作业（第 2.9、8.5 节） |

三组的文件互不重叠。设计文档、OpenAPI、前端生成类型由主控改。集成时主控另外改了：

- `core/worker_runtime.py`：`register_task` 透传 `soft_time_limit`、`time_limit`；
- `retrieval/evaluation.py`：`evaluate` 接收 `attribution`；
- `enums.py`：放 `EvalRunStatus`；
- `tests/security/test_knowledge_retrieval_guards.py`：补上评测作业的两个查询路由。

## 2 数据模型

主键都是 UUIDv7（`UUIDPrimaryKeyMixin`），对外按字符串返回。路径里的 id 不是合法 UUID 时按 404 处理。时间一律为 UTC。

### 2.1 `knowledge_base`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | 主键 |
| name | varchar(128) | 名称规则同 IAM（`app/iam/schemas/names.py`）；同一所有者下不要求唯一 |
| description | varchar(512) null | |
| owner_id | varchar(64) | IAM 用户 id |
| status | varchar(16) | `active` / `deleting` |
| space_id | int | 服务空间：检索只读这个 |
| pending_space_id | int null | 迁移目标 |
| previous_space_id | int null | 切换或回滚之后、处于保留期的空间 |
| parse_mode | varchar(8) | `auto` / `local` / `ocr` |
| allow_external_parse | bool | |
| ocr_model_or_route | varchar(128) null | 为空时用配置 `KNOWLEDGE_OCR_DEFAULT_ROUTE`；那里也为空，就是没有 OCR |
| rerank_model_or_route | varchar(128) null | 为空时用配置 `KNOWLEDGE_RERANK_DEFAULT_ROUTE`；那里也为空，就不重排 |
| figure_mode | varchar(16) | `off` / `describe`，默认 `off`；不为 `off` 时库里 CHECK 要求 `allow_external_parse`（knowledge-figures-v1.md 第 7 节） |
| figure_model_or_route | varchar(128) null | 图片理解用的视觉模型；为空时用配置 `KNOWLEDGE_FIGURE_DEFAULT_ROUTE` |
| figure_max_per_document | int | 1–500，默认 50 |
| chunk_policy | jsonb | `ChunkPolicy` |
| retrieval_defaults | jsonb | `RetrievalDefaults` |
| access_controlled | bool | 给前台检索用，本期只存不用 |
| term_version | int | 术语表每改一次加 1 |
| chunk_count | int | 已启用的分块数，由收尾后的统计刷新；检索据此决定要不要走精确扫描 |
| document_count | int | 未删除的文档数 |
| last_eval | jsonb null | 最近一次评测报告 |
| version、created_at、updated_at | | `VersionedMixin`、`TimestampMixin` |

约束：`space_id`、`pending_space_id`、`previous_space_id` 中的非空值两两不同（CHECK）。

索引：`(owner_id)`。

**写集合**（`spaces/write_set.py`）是三个空间字段中非空值的元组，按「服务空间、迁移目标、保留期空间」的顺序排列。写向量的地方都要写满写集合里的每个空间。

### 2.2 `kb_document`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | |
| kb_id | uuid | 外键指向 knowledge_base，ON DELETE CASCADE |
| name | varchar(255) | 原文件名，经 `sanitize_filename` 处理 |
| mime_type | varchar(128) | |
| size_bytes | bigint | |
| sha256 | varchar(64) | 上传时客户端声明；解析时核对，不一致就失败，错误码 `CHECKSUM_MISMATCH` |
| storage_key | varchar(512) | `raw/{kb_id}/{document_id}/{filename}` |
| status | varchar(16) | `uploading` / `processing` / `ready` / `failed` / `deleting` |
| stage | varchar(16) null | `parse` / `ocr` / `figure` / `chunk` / `embed`（`figure` 由迁移 0006 放开，见 knowledge-figures-v1.md）。状态是 processing 时，表示下一个或正在执行的阶段；状态是 failed 时，表示失败的阶段 |
| enabled | bool | 用户意图，默认 true |
| active_version | int | 正在提供检索的版本，0 表示还没有 |
| build_version | int null | 正在构建的版本 |
| page_count | int null | |
| parse_report | jsonb | 第 4.6 节 |
| ocr_jobs | jsonb null | OCR 作业句柄与页映射（结构见第 4.5 节）；重新解析时置 NULL |
| error_code | varchar(64) null | 第 13 节 |
| error_detail | varchar(1024) null | 给人看的原因，不放密钥、内部地址 |
| lease_token | uuid null | 认领令牌 |
| lease_until | timestamptz null | 租约到期时间。OCR 轮询期间兼作「不早于此时再巡检」 |
| attempts | int | 当前阶段的认领次数 |
| uploaded_by | varchar(64) | |
| created_at、updated_at | | |

索引：

- 部分唯一索引 `(kb_id, sha256) WHERE status <> 'deleting'`：按 sha256 去重；
- `(kb_id, created_at DESC)`：列表用；
- 部分索引 `(status, lease_until) WHERE status IN ('uploading','processing','deleting')`：巡检用。

### 2.3 `kb_paragraph`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | |
| kb_id | uuid | 冗余，方便按库批量删除 |
| document_id | uuid | 外键指向 kb_document，ON DELETE CASCADE |
| doc_version | int | |
| position | int | 在文档内的顺序，从 0 开始 |
| title_path | text[] | 标题路径，不含文档名 |
| content | text | 段落正文，即检索返回的单位 |
| content_sha | varchar(64) | `text.paragraph_sha(content)`：正文 `fold` 后的 sha256。评测用例按它找段落，重建后段落 id 会变，它不变 |
| page_start、page_end | int null | 从 1 开始 |
| token_count | int | 估算值，按预算截断时用 |

索引：`(document_id, doc_version, position)`、`(kb_id, content_sha)`。

### 2.4 `kb_chunk`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | |
| kb_id | uuid | |
| document_id | uuid | 外键指向 kb_document，ON DELETE CASCADE |
| paragraph_id | uuid | 外键指向 kb_paragraph，ON DELETE CASCADE |
| doc_version | int | |
| position | int | 在文档内的顺序 |
| source_type | smallint | 0 正文；1 关联问题、2 图片描述先预留 |
| content | text | 分块正文 |
| content_sha | varchar(64) | `sha256_hex(embed_text(title_path, content))`，向量按这个值核对 |
| tsv | tsvector | 应用里拼成的字面量（第 3 节） |
| analyzer_version | smallint | |
| term_version | int | 生成 tsv 时所用术语表的版本 |
| enabled | bool | 默认 false，收尾时才置为 true |

索引：

- `GIN (kb_id, tsv) WHERE enabled`：需要 `btree_gin`；
- `(document_id, doc_version)`；
- `(kb_id, id)`：回填时按库、按 id 游标扫描。

### 2.5 `kb_chunk_vector`（按空间分区）

```sql
CREATE TABLE kb_chunk_vector (
  chunk_id    uuid        NOT NULL REFERENCES kb_chunk (id) ON DELETE CASCADE,
  space_id    integer     NOT NULL,
  kb_id       uuid        NOT NULL,
  document_id uuid        NOT NULL,
  enabled     boolean     NOT NULL,
  content_sha varchar(64) NOT NULL,
  embedding   vector      NOT NULL,           -- 不写维度，维度由分区索引的表达式决定
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (chunk_id, space_id)            -- chunk_id 在前：级联删除和按分块写入都走主键
) PARTITION BY LIST (space_id);
```

每个空间一个分区，由 `vectors.layout.ensure_space_partition` 创建。它可以重复执行：

```sql
-- 先用 to_regclass 查分区和两个索引，都在就直接返回
SELECT pg_advisory_xact_lock(<常量>, :space_id);
-- 记下原 lock_timeout，用 set_config(…, true) 临时设为 5s，建完再恢复
CREATE TABLE IF NOT EXISTS kb_chunk_vector_s{N} PARTITION OF kb_chunk_vector FOR VALUES IN ({N});
CREATE INDEX IF NOT EXISTS kb_chunk_vector_s{N}_hnsw
  ON kb_chunk_vector_s{N} USING hnsw ((embedding::{T}({D})) {T}_cosine_ops);
CREATE INDEX IF NOT EXISTS kb_chunk_vector_s{N}_kb_doc ON kb_chunk_vector_s{N} (kb_id, document_id);
```

- `{N}` 和 `{D}` 只取模型中心 embedding_space 里的整数；`{T}` 只能是 `vector` 或 `halfvec`。
- 维度上限：`vector` 最多 2000 维，`halfvec` 最多 4000 维。模型中心建空间时就做校验。
- 新建知识库、发起迁移时，在业务写之前调用一次。
- 检索 SQL 里的向量表达式必须和索引表达式逐字一致。`vectors.layout` 提供：
  - `cosine_distance(layout, column, "q")`：SQLAlchemy Core 表达式 `CAST(列 AS vector(D)) <=> CAST(:q AS vector(D))`，检索一律用它拼语句；
  - `vector_expr(layout, column)`、`query_cast(layout, param)`：同样的表达式的字符串形式，只给 DDL 和排查用。用 f-string 拼 SELECT 会被 ruff S608 拦下。
- 集成测试 `test_knowledge_skeleton_pg.py` 用 EXPLAIN 验证过：这个表达式能走 `kb_chunk_vector_s{N}_hnsw`，`tsv @@ CAST(:q AS tsquery)` 能走 `ix_kb_chunk_kb_tsv`。

### 2.6 `kb_space_migration`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | |
| kb_id | uuid | 外键指向 knowledge_base，ON DELETE CASCADE |
| from_space_id、to_space_id | int | |
| status | varchar(16) | 第 9 节状态机 |
| auto_switch | bool | 校验通过后自动切换 |
| cursor_chunk_id | uuid null | 回填游标 |
| sweep_round | int | 第几轮补扫 |
| total_chunks、done_chunks | int | 进度 |
| eval_report | jsonb null | 新旧两个空间的指标 |
| eval_passed | bool null | null 表示没有评测集、未评测 |
| force_reason | varchar(512) null | 评测不达标时强制切换要填的理由 |
| created_by、switched_by | varchar(64) | |
| switched_at、retire_after、finished_at | timestamptz null | |
| error_code、error_detail | | |
| lease_token、lease_until | | 同文档 |
| created_at、updated_at | | |

部分唯一索引：`(kb_id) WHERE status NOT IN ('retired','canceled')`，保证一个库同时只有一个未结束的迁移。

### 2.7 `kb_term`、`kb_eval_case`

- `kb_term`：
  - 列：id、kb_id（级联删除）、term varchar(64)、created_by、created_at；
  - 唯一约束 `(kb_id, term)`；
  - term 存规范化后的值（第 3 节）。
- `kb_eval_case`：
  - 列：id、kb_id（级联删除）、question varchar(500)、expected_paragraph_ids uuid[]（1 到 20 个）、expected_paragraph_shas varchar(64)[]、created_by、created_at、updated_at。
  - 两个数组一一对应（CHECK `cardinality` 相等）：建用例时传段落 id，服务端从当前段落取出 `content_sha` 一起存下。
  - 评测按 `content_sha` 匹配：重建（包括改分块策略）后段落 id 全变了，只要段落正文没变，用例照样有效。
  - 失效：期望段落的 `content_sha` 在库里在服务的段落中都找不到了（正文改了或文档删了）。评测时跳过这些用例，并在报告里列出来。

### 2.8 对象存储

```text
raw/{kb_id}/{document_id}/{filename}     原文件（预签名 POST 直传）
parsed/{document_id}/blocks.json         解析结果（第 4.1 节），分块的唯一输入
parsed/{document_id}/content.md          由 blocks 渲染，给人看
parsed/{document_id}/local.json          需要 OCR 时先存本地解析出的页
parsed/{document_id}/ocr/{n}.json        第 n 个 OCR 作业的结果，已归一化
parsed/{document_id}/figures/{sha256}    要识别的图片，处理过的 PNG 或 JPEG（knowledge-figures-v1.md 第 3.3 节）
parsed/{document_id}/figures.json        图片描述（同上第 5.5 节）
```

键函数放在 `app/core/storage.py`：`raw_document_key`（已有）、`parsed_blocks_key`、`parsed_markdown_key`（已有）、`parsed_local_key`、`parsed_ocr_key`、`parsed_figure_key`、`parsed_figures_key`、`document_prefixes(kb_id, document_id)`。

### 2.9 `kb_eval_run`（第二轮）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | 主键 |
| kb_id | uuid | 外键，级联删除 |
| status | varchar(16) | `queued` / `running` / `succeeded` / `failed` |
| options | jsonb null | 提交时的 `RetrievalOptions` |
| requested_by | varchar(64) | 提交人 |
| attempts | int | 认领一次加 1，最多 3 次 |
| lease_token、lease_until | | 同文档 |
| report | jsonb null | 成功时的报告，内容和写进 `last_eval` 的相同 |
| error_code | varchar(64) null | 失败原因，见第 13 节 |
| started_at、finished_at | timestamptz null | 第一次认领、进入终态的时间 |
| created_at、updated_at | | |

索引：

- 部分唯一索引 `(kb_id) WHERE status IN ('queued','running')`：一个库同时只有一个未结束的评测；
- `(kb_id, created_at DESC)`：列表用。

每个库只留最近 20 条已结束的记录，提交新评测时在同一事务里删掉更早的。

## 3 文本分析（`app/knowledge/text/`，骨架）

- **规范化**：`fold(text)` 依次做 NFKC、`casefold()`，再把连续空白合成一个空格。术语、索引、查询都用它。
- **分词** `Analyzer.tokens(text, terms) -> list[str]`：
  1. 先 `fold`，再用术语前缀树做最长匹配，命中的整段作为一个词；同时输出 jieba 对这段切出的子词（不含整段本身），让「网关」也能命中术语「大模型网关」。术语段不过停用词过滤；
  2. 其余片段交给 jieba 的 `lcut_for_search`；
  3. 去掉停用词、单个 ASCII 字母，以及不含字母、数字、汉字的词；
  4. 单个词超过 64 个字符时丢掉。
  - 英文术语按单词边界匹配：术语 `api` 不会命中 `rapid` 里的那三个字母。
- **jieba**：
  - 全进程只有一个 `jieba.Tokenizer`，第一次用时加锁初始化；
  - 不往里面 `add_word`，每个库的术语只走前缀树；
  - 前缀树按 `(kb_id, term_version)` 在进程内做 LRU 缓存，容量 256。
- **版本**：`ANALYZER_VERSION = 1`。分词规则一改，就加 1，后台重算词位。
- **tsvector 字面量** `build_tsvector(title_path, content, terms) -> str`：
  - 标题词在前，权重 A；正文词在后，不标权重（即默认的 D）；
  - 位置从 1 开始顺序编号，超过 16383 的按 16383 算；
  - 每个词最多保留 256 个位置，词长超过 2047 字节的丢掉；
  - 词用单引号包起来，词里的 `'` 写成 `''`，`\` 写成 `\\`。
  - 同一个词的所有位置合并成一项，例：`'安装':1A,3 '指南':2A '步骤':4`。
- **tsquery 字面量** `build_tsquery(query, terms) -> str | None`：
  - 去重后的词用 ` | ` 连接，最多 32 个；
  - 没有词时返回 None，检索就跳过关键词路。
  - SQL 里写 `CAST(:q AS tsquery)`，不经过 `to_tsquery`，所以 PG 的解析器不会再拆一次词。
- **查询时的术语**：用参与检索的所有知识库的术语并集。
- **段落哈希** `paragraph_sha(content)`：`sha256_hex(fold(content))`，写入 `kb_paragraph.content_sha`，评测用例靠它在重建后找回期望段落。段落的哈希只能用这个函数。
- **向量化输入** `embed_text(title_path, content)`：
  - 格式为 `" > ".join(title_path) + "\n" + content`；没有标题时只用 content。
  - 分块时算 `content_sha`、向量化时拼输入，都只能用这一个函数。
- **token 估算**：用 `app.model_hub.catalog.tokenizer.estimate_text_tokens`。

## 4 解析

### 4.1 块结构（`ingest/parsing/ir.py`，骨架）

```python
class BlockKind(StrEnum):
    HEADING = "heading"; PARAGRAPH = "paragraph"; LIST_ITEM = "list_item"
    TABLE = "table"; CODE = "code"; FORMULA = "formula"; CAPTION = "caption"
    FIGURE = "figure"      # 待识别的图片，只活到 chunk 阶段（knowledge-figures-v1.md 第 2 节）

@dataclass(frozen=True, slots=True)
class Block:
    kind: BlockKind
    text: str              # 表格是 Markdown 表格文本，公式是 LaTeX
    level: int = 0         # 标题层级 1–6，其余为 0
    page: int | None = None  # 从 1 开始；没有页概念的格式为 None
    figure: str | None = None  # FIGURE 块的图片 sha256

@dataclass(frozen=True, slots=True)
class ParsedDocument:
    blocks: tuple[Block, ...]
    page_count: int | None
    ocr_pages: tuple[int, ...] = ()   # 本地提取不出文字、需要 OCR 的页（从 1 开始）
    warnings: tuple[str, ...] = ()    # 机器可读的短码，如 "ocr_skipped_pages:3,7"
    figures: tuple[FigureNote, ...] | None = None   # 图片计数，见 knowledge-figures-v1.md 第 2 节
    figure_images: Mapping[str, bytes] = {}         # 要识别的图片原始字节，解析阶段存完就丢
```

- `figures`、`figure_images` 不写进 `blocks.json`：解析阶段把前者汇总进 `parse_report.figures`，图片告警并进 `warnings`；后者处理后存进对象存储。
- `dump_blocks(doc, report)` 和 `load_blocks(raw)` 负责 `blocks.json` 的读写。现在写版本 2（FIGURE 块多一个 `f` 键），版本 1 照常能读。
- JSON 格式：`{"version":1,"page_count":12,"ocr_pages":[3,7],"warnings":["…"],"blocks":[{"k":"heading","t":"…","l":1,"p":3},…],"report":{…}}`；`l`、`p` 为默认值时省略。幻灯片式 PDF 另有 `"page_titles":true`（不是时不写），合并 OCR 结果时要用（knowledge-figures-v1.md 第 8.4 节）。
- `load_blocks` 返回 `(ParsedDocument, report)`，格式不对时抛 `ValueError`。`local.json` 用同一格式。
- `render_markdown(blocks)` 负责渲染 `content.md`。

### 4.2 插件与注册表（`ingest/parsing/registry.py`，骨架）

```python
class ParserPlugin(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def extensions(self) -> frozenset[str]: ...   # 小写，带点，如 ".docx"
    def matches(self, head: bytes) -> bool: ...   # 用文件开头的魔数核对类型
    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument: ...
```

- 插件是同步的纯函数：输入字节，输出块结构，不碰数据库、密钥和网络。
- 解析只在 worker 里跑。
- 按扩展名选插件，然后用魔数核对，不一致就报 `UNSUPPORTED_FILE_TYPE`。
- `register(plugin)` 遇到扩展名重复会抛错。
- `plugin_for(filename) -> ParserPlugin`；`supported_extensions() -> frozenset[str]` 是 worker 侧的权威表。
- 上传接口不 import 解析包（插件导入时会拉起 pypdfium2、python-docx、openpyxl、lxml，约 0.7 秒），改用 `app/knowledge/file_types.py` 的 `UPLOAD_EXTENSIONS`、`extension_of`。两张表是否一致由 `tests/unit/test_knowledge_file_types.py` 检查，同一个测试还沿导入链确认文档服务够不到 `app.knowledge.ingest`。
- 插件在 `ingest/parsing/plugins/__init__.py` 里集中注册，加一个插件就在这里加一行。

| 扩展名 | 插件 | 要点 |
| --- | --- | --- |
| `.txt` | text（骨架） | 用 charset-normalizer 判断编码，按空行分段 |
| `.csv`、`.tsv` | csv（v2，`plugins/csv_table.py`） | 解码同 text。`.tsv` 按制表符分列，`.csv` 在逗号、分号、制表符、竖线里探测分隔符，探测不出按逗号；首行当表头，按 50 行一组出表格块，每组都重复表头 |
| `.md`、`.markdown` | markdown（K1） | 用 markdown-it-py 的 token 流：标题、段落、列表项、代码块、表格。图片只留有意义的替代文字：「图片」「image」、文件名这类自动填的丢掉。内嵌 data URI 的图片在解析前整段换成替代文字（URI 里常有空格和成对括号，如公众号的懒加载占位图，解析器认不出，几百字会当成正文） |
| `.html`、`.htm` | html（K1） | BeautifulSoup 的 `html.parser`。丢掉 script、style、noscript、template；h1–h6、p、li、table、pre 分别映射成对应的块 |
| `.docx` | docx（K1） | 按正文顺序遍历段落和表格。样式 `Heading N`、`标题 N` 或大纲级别（段落自带的，或沿 basedOn 继承来的）映射为标题；`Caption`、`题注` 样式（包括沿 basedOn 继承来的）映射为 CAPTION；`List`、`列表` 开头的样式和带编号的段落映射为列表项；表格转成 Markdown |
| `.xlsx` | xlsx（K1） | openpyxl，`read_only=True, data_only=True`。每个工作表出一个标题块，再按 50 行一组出表格块，每组都重复表头 |
| `.pptx` | pptx（K1） | 每页幻灯片：有标题就出一个标题块，再出正文段落和表格，page 为幻灯片序号 |
| `.pdf` | pdf（K1） | 用 pypdfium2 逐页取文字。去掉空白后不足 `MIN_TEXT_CHARS = 20` 个字符的页记进 `ocr_pages`；有文字的页按空行分段，段里的编号标题行（「第一章」「一、」「（一）」「1.1」等，`parsing/numbered_headings.py`）单独成标题块，层级在全部页读完后按出现过的编号种类排。整份是幻灯片（横版页、每页字少）时，每页再取一行作 1 级的页标题（`parsing/slides.py`），编号标题从 2 级排起（knowledge-figures-v1.md 第 8.4 节） |
| `.png`、`.jpg`、`.jpeg`、`.bmp`、`.tif`、`.tiff`、`.webp` | image（K1） | 不提取文字，返回 `page_count=1, ocr_pages=(1,)` |

K1 还提供（已实现）：

- `pdf.build_sub_pdf(data, pages: Sequence[int]) -> bytes`：pages 从 1 开始，严格按传入顺序抽页，子 PDF 第 i 页（从 0 起）对应原文第 `pages[i]` 页；pages 为空或越界抛 `ValueError`，PDF 打不开、另存失败抛 `ParseError`。每次调用都重新打开原文件，按 100 页、30 MB 拆作业由 K5 循环调用；
- `pdf.page_count(data) -> int`：打不开时抛 `ParseError`（有打开密码为 `ENCRYPTED_FILE`，其余 `PARSE_FAILED`）；
- PDFium 不是线程安全的，`pdf.py` 里所有调用都在一把模块锁里，对象用完即关；
- `plugins.text.decode_text(data) -> str`：BOM、严格 UTF-8、编码探测，markdown、html、csv 插件共用。

插件名（写进 `parse_report.plugin`）：text、csv、markdown、html、docx、xlsx、pptx、pdf、image。

### 4.3 限制与不可信文件（`ingest/parsing/limits.py` 骨架；`ooxml.py` 由 K1 写）

`ParseLimits` 的字段如下，默认值取自配置（第 14 节）：

- `max_pages = 2000`
- `max_chars = 10_000_000`
- `max_unzipped_bytes = 512 MiB`
- `max_zip_entries = 10000`
- `max_compression_ratio = 200`

超出时抛 `ParseError(code, detail)`。错误码有：

- `TOO_MANY_PAGES`
- `TEXT_TOO_LONG`
- `ARCHIVE_BOMB`
- `ENCRYPTED_FILE`：有用户密码的 PDF；
- `UNSUPPORTED_FILE_TYPE`
- `PARSE_FAILED`：其余库内异常，原文只进日志，不进 `error_detail`。

docx、xlsx、pptx 解析之前，先调用 `ooxml.check_archive(data, limits)`。它只读 zip 目录，不解压，检查三项：

- 条目数；
- 解压后的总大小；
- 单个条目的压缩比：只查解压后不小于 `RATIO_CHECK_MIN_BYTES = 1 MiB` 的条目。未压缩位图、重复的表格 XML 常超 200 倍，但小条目炸不了内存，总量另有上限兜底。

另外两个检查：

- `ooxml.looks_like_package(head)`：zip 或 CFB 魔数。加了打开密码的 OOXML 是 CFB 容器，里面有 `EncryptedPackage` 时报 `ENCRYPTED_FILE`，没有则是旧版 doc、xls、ppt，报 `UNSUPPORTED_FILE_TYPE`；zip 条目带加密标志也报 `ENCRYPTED_FILE`。
- `ooxml.check_main_part(data, content_types)`：用 defusedxml 读 `[Content_Types].xml`，主部件类型不符（比如 xlsx 改名成 .docx）报 `UNSUPPORTED_FILE_TYPE`。

xlsx 另有单元格计数上限（空单元格也算，上限取 `max_chars`），防止只写坐标的超大稀疏表拖死 openpyxl。

依赖里加 `defusedxml`，openpyxl 会自动使用它；python-docx 和 python-pptx 用的是 `resolve_entities=False` 的 lxml 解析器。

### 4.4 解析计划（`ingest/parsing/planner.py`，骨架）

```python
@dataclass(frozen=True, slots=True)
class ParseDecision:
    ocr_pages: tuple[int, ...]      # 要送 OCR 的页；() 表示不调 OCR
    whole_file: bool                # True：整份文件送 OCR（ocr 模式，或图片）
    error_code: DocumentErrorCode | None   # 不为 None 时，文档直接以该码失败
    warnings: tuple[str, ...]
    needs_ocr: bool                 # 属性：whole_file 或 ocr_pages 非空

def decide(*, mode: ParseMode, parsed: ParsedDocument, ocr_available: bool,
           is_image: bool, is_pdf: bool = False) -> ParseDecision
```

`ocr_available` 的含义：知识库或配置里有 OCR 路由。是否允许外发由网关按驻留级别把关，不在这里判断。

有页要 OCR 却不调时，解析计划写明原因（2026-12-22）：仅本地模式记 `PARSE_MODE_LOCAL`，没有 OCR 路由记 `OCR_ROUTE_MISSING`。只跳过其中几页时，警告是 `ocr_skipped_pages:…` 加 `ocr_rejected:<原因码>`，和下面网关拒绝时一样，界面上显示成「第 3、7 页未识别」「OCR 不可用：解析模式为仅本地」两条。

提交时被网关拒绝、且原因是驻留级别或路由下没有可用候选（例如外发开关关着、路由里只有云端模型）时，由 OCR 阶段（K5）按「OCR 不可用」收尾：auto 模式且 `local.json` 里有文字时，退回本地结果，加警告 `ocr_skipped_pages:…` 和 `ocr_rejected:<原因码>`，进入分块；其余情况（ocr 模式、图片、全是扫描页）以 `OCR_UNAVAILABLE` 失败。

- 原因码：`MODEL_DATA_SOVEREIGNTY_VIOLATION`（驻留越界）、`DOC_PARSE_JOB_UNSUPPORTED`（路由下没有支持作业的候选）、`MODEL_NOT_FOUND_OR_DISABLED`、`MODEL_ROUTE_DISABLED`（规划阶段就不可用，这两个是普通 `AppError`）、`OCR_ROUTE_MISSING`（没有 OCR 路由：解析时就没有的由解析计划记，解析之后被删的由 OCR 阶段记）；解析计划还会记 `PARSE_MODE_LOCAL`（仅本地模式）。
- 「auto 模式」按解析时的计划判断：`parse_report.ocr_whole_file` 为 false，就是 PDF 的部分页送 OCR，不看之后改过的 `parse_mode`。
- 退回本地时 parse_report 里 `pages_ocr=0`、`ocr_model=null`。

| 模式 | 规则 |
| --- | --- |
| local | 从不调 OCR。所有页都需要 OCR（或本地没有文字）时，报 `OCR_REQUIRED`；只有部分页需要时，给出警告 `ocr_skipped_pages:…` 和 `ocr_rejected:PARSE_MODE_LOCAL` |
| auto | 有页需要 OCR 时：有 OCR 路由就只送这些页。没有时跳过这些页，警告 `ocr_skipped_pages:…` 和 `ocr_rejected:OCR_ROUTE_MISSING`；所有页都需要 OCR（或本地没有文字）时报 `OCR_UNAVAILABLE` |
| ocr | PDF 和图片整份送 OCR；OCR 不可用时报 `OCR_UNAVAILABLE`。其他格式照常在本地解析 |
| 图片 | 不论模式，都整份送 OCR；OCR 不可用时报 `OCR_UNAVAILABLE` |

### 4.5 OCR（K5 写知识库侧，M1 写模型中心侧）

模型中心的作业接口（结构和门面属于骨架，实现在 M1 的 `doc_jobs.py` 和驱动里）：

```python
# app/model_hub/domain/multimodal_ir.py
class LayoutKind(StrEnum):
    TITLE = "title"; TEXT = "text"; TABLE = "table"; FORMULA = "formula"; CODE = "code"
    CAPTION = "caption"; IMAGE = "image"; HEADER = "header"; FOOTER = "footer"; OTHER = "other"

@dataclass(frozen=True, slots=True)
class ParsedLayoutBlock:
    page_index: int        # 提交文件内的页序号，从 0 开始
    kind: LayoutKind
    text: str              # 表格是 Markdown；图片是图注或空串
    level: int = 0         # 标题层级；上游给不出时为 1
    region: tuple[float, float, float, float] | None = None
    # 只有图片区域有：(x0, y0, x1, y1)，左上角原点的 0–1 比例；百度按 position ÷ meta 页宽高换算

@dataclass(frozen=True, slots=True)
class DocumentParseJobRequest:
    model_or_route: str
    file_bytes: bytes
    filename: str
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)

@dataclass(frozen=True, slots=True)
class DocumentParseJobHandle:
    provider_id: str; model_id: str; model_name: str; protocol: ProtocolKind
    credential_id: str | None; endpoint_url: str
    status: AsyncJobStatus; upstream_job_id: str | None
    error_code: str | None = None; error_detail: str | None = None
    page_count: int | None = None; cost_cny: float = 0.0
    def dump(self) -> dict[str, Any]: ...            # 只含基本类型，不含密钥
    @classmethod
    def load(cls, data: Mapping[str, Any]) -> "DocumentParseJobHandle": ...

@dataclass(frozen=True, slots=True)
class DocumentParseJobResult:
    handle: DocumentParseJobHandle
    blocks: tuple[ParsedLayoutBlock, ...] = ()  # 只有 SUCCEEDED 时才有

# ModelHubService
async def submit_document_parse_job(self, request: DocumentParseJobRequest) -> DocumentParseJobHandle
async def poll_document_parse_job(self, handle: DocumentParseJobHandle) -> DocumentParseJobResult
```

- **提交**：
  - 按路由逐个尝试候选模型，提交失败才换下一个；作业一旦提交成功，上游后来失败也不换模型。
  - 限流、凭据冷却、驻留级别校验、计量，都复用网关现有的执行内核。
- **轮询**：成功时，驱动下载结果、归一化成 `ParsedLayoutBlock`，并按 `cost_page_num` 计费（计费单位为页）。

百度文档解析驱动（M1）：

- **协议与鉴权**：
  - 新增 `ProtocolKind.BAIDU_DOC_PARSE`、`AuthType.BAIDU_AIP`（骨架加枚举）。
  - 凭据是 JSON `{"api_key": "...", "secret_key": "..."}`。
  - 换令牌：`POST {供应商 base_url}/oauth/2.0/token?grant_type=client_credentials&client_id=…&client_secret=…`，请求体为空；默认 base 下就是官方地址，AK/SK 只发往业务接口所在的主机。复用 `OAuth2TokenCache` 的进程内缓存和 Redis 缓存（`resolve_cached` 并发只换一次，`discard` 只删被拒的那份）；令牌 30 天有效。
  - 实现在 `adapters/baidu_aip_auth.py`；它在导入时给 httpx 的 logger 挂了脱敏过滤器。
  - 令牌放在查询参数 `access_token` 里。凡是带这个参数的 URL，都不能写进日志、异常文本或执行详情。
- **接口**：
  - 提交：`POST {base}/rest/2.0/brain/online/v2/{model.name}/task`，`application/x-www-form-urlencoded`。参数有 `file_data`（base64）、`file_name`，以及白名单内的选项。选项来自模型的 `api_options["parse_options"]`，按模型白名单过滤（`pdf_password`、`need_pdffile_*` 等不放行）。paddle 默认 `merge_tables=true`、`relevel_titles=true`；Unlimited-OCR 的接口没有这两个参数（跨页表格自动合并，标题层级写在 `sub_type`），不发。
  - `parse_image_text`（图内文字识别）不默认发：2026-12-21 实测，对两个模型都没有可见效果，见 knowledge-figures-v1.md 第 0.2 节。
  - 查询：`POST …/task/query`，参数 `task_id`。
  - `model.name` 取 `paddle-vl-parser` 或 `unlimited-ocr-parser`。
- **状态与错误**：
  - `result.status` 的映射：`pending`、`running` → 进行中；`success` → 成功；`failed` → 失败，原因取 `task_error`。
  - HTTP 200 但 `error_code ≠ 0` 也算失败：
    - 110、111：刷新令牌后重试一次；
    - 18：限流，可重试；
    - 17、19、282005：额度用尽，凭据进入冷却；
    - 4（集群超限）按限流处理；1、2、282000（内部错误、服务暂不可用）按 503 处理，可重试；6、14（无权限、IAM 认证失败）按凭据失效处理；
    - 其余按请求错误处理。
  - 提交按非幂等调用处理：只有确定没送达上游的失败才换 Key 或换候选；超时、5xx、没拿到 task_id 时 `request_possibly_sent=True`，网关不自动重提。轮询钉死在句柄记录的模型、供应商、凭据上。
- **结果**：
  - 结果从 `parse_result_url` 下载，大小不超过 64 MiB。
  - 结果主机必须匹配**模型**的 `api_options.result_host_suffixes`（供应商快照没有 api_options），默认 `["bcebos.com"]`，只认 https，否则拒绝。
  - 上游已判成功但结果拿不到或用不了（`DOC_PARSE_RESULT_*`）时，作业记为失败，但照记计量，因为上游已扣费。
  - 下载同样经过出网安全检查。
- **块类型归一**：

  | 上游类型 | LayoutKind |
  | --- | --- |
  | `doc_title` | TITLE，level 1 |
  | `title` | TITLE，level 取 `sub_type`（`title_1`、`title_2`…），取不到为 1 |
  | `paragraph_title` | TITLE，level 取 `sub_type` 里的层级，缺省为 2 |
  | `text`、`content`、`abstract`、`aside_text`、`reference_content`、`ref_text`、`vertical_text` | TEXT |
  | `table` | TABLE，取 `tables[]` 中同一 `layout_id` 的 `markdown` |
  | `display_formula`、`equation` | FORMULA |
  | `algorithm` | CODE |
  | `figure_title`、`image_caption`、`table_caption`、`image_footnote`、`vision_footnote` | CAPTION |
  | `image`、`chart` | IMAGE，带 `region`（`position` 的 `[x, y, w, h]` 除以 `pages[].meta.page_width/page_height`；缺了就是 None） |
  | `header`、`header_image` | HEADER |
  | `footer`、`footer_image`、`number`、`page_number`、`footnote`、`page_footnote` | FOOTER |
  | `seal` 及未知类型 | OTHER |

- **限制**：单个作业不超过 500 页（驱动不解析 PDF，靠 K5 按 100 页拆分保证），base64 后的 `file_data` 不超过 50 MiB（超过 413 `DOC_PARSE_FILE_TOO_LARGE`，空文件 400 `DOC_PARSE_FILE_EMPTY`）。QPS：个人认证 2，企业认证 5，按 2 配。
- **预设**：
  - 预设名 `baidu-aip`：境内云，base 为 `https://aip.baidubce.com`，协议 `BAIDU_DOC_PARSE`，鉴权 `BAIDU_AIP`；
  - 两个 OCR_DOC 模板：`paddle-vl-parser`（显示名 PaddleOCR-VL 1.8）、`unlimited-ocr-parser`（显示名 Unlimited-OCR-2）；
  - 供应商默认限流 `{"rpm": 120, "burst": 2}`；新建供应商没填 rate_limits 时取预设的 `default_rate_limits`。
  - 令牌桶容量 = `max(1, min(rpm, burst))`，不配 burst 时仍是 `max(5, rpm // 6)`；rpm、burst 各自按「模型级优先、再看供应商级」取。burst 取 1 到 1000。
  - 本地令牌桶不够时抛 `LocalRateLimitedError`（对外仍是 429 `MODEL_RATE_LIMITED`）：不冷却凭据、不换 Key，只换候选模型。上游真返回限流时才冷却凭据。
  - 新建 BAIDU_AIP 凭据时校验 JSON 格式，错了返回 400 `INVALID_BAIDU_AIP_CREDENTIAL`。
- **计量幂等**：作业终态的计量带 `idempotency_key = doc_parse_job:sha256(供应商 id、模型 id、上游作业号)`。`model_usage_log.idempotency_key` 上有部分唯一索引（迁移 `20261221_0004`），写入时 `ON CONFLICT DO NOTHING`：轮询到成功后、落库前崩溃，下次再轮询也只记一次。OTel span 仍会重发一次。
- **冷却范围**（第二轮 T2）：异常上的 `cooldown_scope` 决定冷却挡住什么。
  - `model`：只挡住这把凭据调这个模型（按模型 id 计），同一把凭据调别的模型照常。上游 429（`ModelRateLimitedError`）和百度的 17、19、282005（接口额度用尽，百度按接口计额度和 QPS）属于这一类。只记在进程内和 Redis（键 `mh:cred:cd:{凭据 id}:m:{模型 id}`，TTL 为冷却秒数），不写凭据行的 `status`、`cooldown_until`：写了会经目录缓存挡住所有模型。
  - `credential`：整把凭据都不能用。鉴权失败、账户欠费（`ModelCredentialError` 的默认值）属于这一类，行为和以前一样：进程内、Redis、凭据行三处都记。
  - 选 Key 时两类都查：先查凭据级，再查（凭据，模型）级。凭据级冷却的读法不变。
  - 本地令牌桶不够（`LocalRateLimitedError`）仍然不冷却、不换 Key。
  - 以前「主、备模型各建一个供应商」的绕法不再需要，已经这样建的照常能用。
  - 实现（T2）：
    - 进程内的短冷却和长隔离分开记，长隔离期内再来一次 429 不会把解冻时刻提前；
    - 选 Key 时一次 `MGET` 取所有候选凭据的两类 Redis 键，读失败退回进程内的视图；
    - TTL 向上取整，不短于进程内的冷却。
  - 已知限制：
    - 后台凭据列表的状态来自凭据行，看不到模型级冷却，只能查日志（记凭据 id、模型 id、错误码、秒数）；
    - `clear_state_async(凭据)` 清掉本进程的模型级记录，以及本进程记过的 Redis 键，别的进程写的模型级键靠 TTL 过期，不扫描 Redis；
    - 轮询 OCR 作业时，如果钉住的凭据正好对这个模型在冷却中，轮询会报无可用 Key，等冷却过了再轮询。以前凭据级冷却也这样，而且还会连带别的模型。
- **凭据恢复**（2026-12-21，见 model-hub-v2.md 第 1 节 MH-B1）：
  - 凭据行的 `exhausted`（账户额度用尽）和 `cooldown` 一样，只在 `cooldown_until` 之前挡住；过了截止时刻自动再试。额度用尽的冷却按异常的 `cooldown_seconds` 算（1800 秒）。只有 `invalid`、`disabled` 会一直挡住。
  - 调用成功后，快照里凭据不是 `enabled`、也不是 `disabled` 时复位：先清这把凭据的凭据级冷却（进程内和 Redis），再写 `status=enabled`、`consecutive_failures=0`、`cooldown_until=null`，保留 `last_error`。SQL 带 `status != 'disabled'`，不会和管理员停用打架。`invalid` 的凭据正常选 Key 时选不到，只有轮询作业钉住原凭据并且成功时才会被复位：调用成功就说明这把 Key 能用了。
  - 后台凭据列表显示「有效状态」：`cooldown`、`exhausted` 过了截止时刻就显示正常，读取时算，不写库。

知识库侧（K5）：

1. **`ocr_submit_document`**：
   - 按 `ParseDecision` 取页：整份文件，或用 `build_sub_pdf` 拆出的子 PDF；
   - 每个作业不超过 `KNOWLEDGE_OCR_PAGES_PER_JOB = 100` 页、原始字节不超过 30 MB，超过就继续拆；
   - 每个作业都用 `AttributionContext(user_id=uploaded_by, max_data_residency=internal 或 domestic)` 提交，驻留级别由 `allow_external_parse` 决定；
   - 句柄连同页映射（作业内页序号 → 原文页码）写进 `ocr_jobs`。
2. **`ocr_poll_document`**：
   - 轮询所有未完成的作业，间隔 `KNOWLEDGE_OCR_POLL_SECONDS = 10`，用 Celery countdown 重新投递自己；
   - 每完成一个作业，就把归一化结果写到 `parsed/{doc}/ocr/{n}.json`；图片区域另记在它的 report 的 `figure_regions` 里（`[{"i": 作业内块序号, "p": 原文页码, "r": [x0, y0, x1, y1]}]`），不管开没开图片理解都记；
   - 全部完成后，与 `local.json` 按页合并：
     - HEADER、FOOTER、OTHER 丢掉，CAPTION 保留；IMAGE 在没开图片理解时丢掉，开了时按 `figure_regions` 裁图、放 FIGURE 块（`ingest/ocr_figures.py`，见 knowledge-figures-v1.md 第 3.1 节）；
     - TITLE 转为 HEADING，其余按同名的 BlockKind 映射；
     - `local.json` 有 `page_titles`（幻灯片式 PDF）时，OCR 页上的标题按页整体上提，这一页最高的标题（只有序号的「01」不算）成 1 级，和本地页的页标题同级；
   - 合并结果写入 `blocks.json`；本地页上还有 FIGURE 块时进入 figure 阶段，否则进入分块阶段。
3. **失败**：
   - 任何一个作业失败，文档就以 `OCR_FAILED` 失败；
   - 从本轮第一次进入提交任务算起（解析后进入、手动重试、巡检补投提交都重新计时，轮询不重新计时），超过 `KNOWLEDGE_OCR_TIMEOUT_SECONDS = 3600` 仍未完成，以 `OCR_TIMEOUT` 失败；
   - 已成功的作业结果保留在对象存储里，重试时跳过这些作业；失败和超时未完成的作业在收尾时作废，页回到「没送出」，重试时重新提交；
   - 可重试：429、503、504 和 `MODEL_CREDENTIAL_EXHAUSTED`。一次调用里已有进展（送出或查到了别的作业）时不算失败，落库等下一轮；没有进展才交给 Celery 重试（共 3 次）。其余网关错误直接 `OCR_FAILED`；
   - 提交时 `request_possibly_sent=True` 或超时：不自动重提（可能重复扣费），以 `OCR_FAILED` 失败，提示可以手动重试；
   - 作业失败、超时收尾时，同一事务里写入 `ocr_cost_cny` 和 `ocr_model`。
4. **其他约定**：
   - 30 MB 取 30 MiB（base64 后约 40 MiB，低于网关 50 MiB）；先按页数分组，字节超限再对半拆，逐组惰性生成。
   - 送上游的文件名是 `ocr-{n}{原扩展名}`，不外发原文件名；要送的页正好是全部页、且没超限时直接送原文件。
   - 上游给出越界的 `page_index` 时就近归到作业的首页或末页，不丢文字。
   - 轮询任务的 countdown 是轮询间隔加 2 秒，租约只保留轮询间隔那么久，时钟有偏差时也认领得到。
   - 崩溃窗口：拿到句柄到落库之间崩溃，上游作业成孤儿，巡检补投后重提这几页，最多多扣一个作业的费；先写 `ocr/{n}.json` 再落库，所以库里记成成功的作业，结果一定在对象存储里。

`ocr_jobs` 的结构：

```json
{"version": 1, "started_at": "2026-12-21T08:00:00+00:00", "next_n": 2, "spent_cny": 0.0,
 "jobs": [{"n": 0, "pages": [3, 7], "handle": {"...": "DocumentParseJobHandle.dump()"}}]}
```

- `pages[i]` 是作业内第 i 页对应的原文页码；`n` 对应结果对象 `parsed/{doc}/ocr/{n}.json`，只增不复用。
- `local.json` 的 `ocr_pages` 里没被任何作业覆盖的页，就是还没送出的页。失败的作业不落库；作废作业已产生的费用记进 `spent_cny`。

### 4.6 `parse_report`

```json
{"plugin": "pdf", "pages_total": 120, "pages_local": 112, "pages_ocr": 8,
 "ocr_model": "paddle-vl-parser", "ocr_cost_cny": 0.32, "warnings": ["ocr_skipped_pages:3,7"],
 "analyzer_version": 1}
```

- `ocr_model` 是实际用到的模型；主备都用上时，按页序用逗号连起来。`ocr_cost_cny` 累加各作业的费用（含作废作业已产生的）。
- `ocr_whole_file`：整份送 OCR 时为 true（由解析阶段写）。
- `figures`：插件统计了图片时才有，由解析阶段写，结构见 knowledge-figures-v1.md 第 8.1 节。

## 5 清洗与分块（K2）

**清洗** `clean(blocks) -> tuple[Block, ...]`：

- 统一全角、半角（NFKC），去掉控制字符，把连续空白合成一个。
- 合并断行：行尾不是句末标点、下一行以汉字或小写字母开头时，两行接起来。
- 去页眉页脚：只对有页码的格式做。一页前两行或后两行里的某段文字，如果在至少一半的页上重复出现（页数 ≥ 4 时才判断），就删掉。
- 去水印：以 `http://`、`https://` 或 `www.` 开头、单独成行的网址，在至少 3 个不同的页上出现，就删掉，不管它在页里的位置。OCR 只在部分页上认得出水印（图表盖住的页认不出），达不到页眉页脚「一半的页」的门槛。只认网址：「数据来源：…」这类每页重复、但有内容的说明不删。
- 去公众号样板文字（K-Q2，`ingest/boilerplate.py`）：公众号文章另存成 md、html、pdf 时带上的署名行和界面文字，整行就是这些话时删掉。比较时去掉行内空白；一行超过 80 字不看；表格、代码不看。
  - 署名行：「原创 作者 公众号 2026-12-01 09:30 发表于上海」，要以「原创」开头或以「发表于某地」结尾，只有「名字 日期」的行不删；
  - 引导关注：「点击上方蓝字关注我们」及其变体（带引号、逗号，「蓝色字体」「一键关注」）；
  - 文末界面文字：「预览时标签不可点」「微信扫一扫」「关注该公众号」「继续滑动看下一个」「轻触阅读原文」「阅读原文」，「分享 收藏 点赞 在看」这类至少两个词连在一起的操作栏，含「轻点两下取消赞」的行。
  - 句子里提到的不删（「请点击文末的阅读原文查看」）。
- FIGURE 块原样留着。图片描述在清洗之后才插回（`version_rows.prepare_blocks`，knowledge-figures-v1.md 第 6 节）：页眉页脚、水印、样板文字只在原文里找，插回的描述只用 `normalize_blocks` 逐块规整（NFKC、去不可见字符、压空白、块内合并断行）。原来先插回再清洗，排在页上文字之后的描述把页脚挤出了「末两行」，有图的页页脚删不掉；同一张图在每页都有一份描述时，描述还会被当成页脚删掉。
- `clean_with_stats` 另给清洗统计，只算原文、不含图片描述，分块阶段写进 `parse_report.cleaning`（knowledge-figures-v1.md 第 8.1 节）。

**分段** `build_paragraphs(blocks, policy, *, ocr_pages=()) -> list[ParagraphDraft]`：

- 用标题块维护标题路径栈：遇到 level 为 n 的标题，弹出所有 level ≥ n 的项再压入。
- 只有序号的标题直接忽略，不进标题路径，也不单独成段：不含汉字和字母、最多两位数字，如「01」「02」「3.」，多见于幻灯片的章节过渡页。年份这类 4 位数字的标题保留。
- 同一标题路径下的连续正文块，用换行拼接，长度不超过 `paragraph_max_chars`；超过时在句末切开。
- 没有正文的标题（如只有标题的幻灯片）自己成一段，文字不丢；这一段的标题路径含它自己（先成段再出栈）。原来出栈后才成段，顶层标题的这一段路径为空，又被短段合并并进了上一页。
- 部分页送 OCR 时，OCR 页上认出的标题只管 OCR 页：回到本地解析的页时出栈，没有正文的照样自己成段。`ocr_pages` 取 `blocks.json` 的 `ocr_pages`（送了 OCR 的页）。本地页只认得出编号标题和幻灯片的页标题（PDF 插件，knowledge-figures-v1.md 第 8.4 节），OCR 页上的标题要是一直留在栈里，后面本地页的内容都会挂到它下面。本地页的标题只在离开 OCR 页之后才入栈，OCR 页的标题总在栈顶一段，OCR 页之前的本地标题不受影响。
- 表格、代码各自单独成段。紧挨在表格前的图注（CAPTION，即表题，如 OCR 的 `table_caption`、Word 的题注样式）和表格同一段，放在表格前面；后面不是表格的图注照旧当正文。表格超长时按行切开，每段都重复表头；表格段开头不含竖线的说明行（表题、并进来的引导语）算在表头里一起重复。
- 每段记下起止页码。
- 标题路径去冗余：路径里一个标题的文字被另一个完整包含、且长度不短于对方的一半时（按 `fold` 比较，忽略空白），只留长的那个；完全相同的只留第一次出现的。OCR 常把同一句话认成相邻两级标题，或在下层重复上层的标题。不到一半长的是子节名，保留：「软镜」之于「内窥镜：6月软镜5亿元，硬镜5.5亿元」。
- 合并短段：正文段短于 `chunk_min_chars` 时，并进相邻的正文段或表格段。
  - 紧跟在表格段后面的（注释、数据来源）先并进表格段；其余先看后一段，再看前一段。表格前的引导语（「各级审批人见下表。」）因此并进表格，后面的「注：金额单位为元。」也是，不再各自成很短的段。
  - 对方的标题路径必须以它的路径开头（同一节或它的子节），合并后不超过 `paragraph_max_chars`。
  - 空路径只和空路径合并：空路径是任何路径的前缀，按前缀判断会把第一个标题之前的内容、认不出标题时的图表结论句并进不相干的章节。整份文档都没有标题时照常合并。
  - 合并后的段用对方的标题路径，页码取两段的并集；并进表格段的仍是表格段（分块时按行切、重复表头）。
  - 不同小节之间不合并：幻灯片里只有图表标题的页各自保留，页标题里的关键数字靠标题路径参与检索。

**分块** `build_chunks(paragraph, policy) -> list[str]`：

- 在句末断开，块长在 `chunk_min_chars` 到 `chunk_max_chars` 之间。
- 相邻块重叠 `overlap_sentences` 句。
- 单句超过 `chunk_max_chars` 时，按长度硬切。
- 句末判断：`。！？；` 和 `.!?;` 后面跟空白，或者遇到换行。

**约束**：

- 整份文档没有任何文字时，以 `EMPTY_DOCUMENT` 失败。
- 段落和分块的 `position` 都从 0 开始连续编号。

## 6 入库流水线（K2）

### 6.1 状态与阶段

```text
uploading ──complete──▶ processing(parse) ─▶ processing(ocr)? ─▶ processing(figure)? ─▶ processing(chunk) ─▶ processing(embed) ─▶ ready
     │                        │ 任一阶段失败 ▼
     └─(过期清理)               failed(stage) ──retry──▶ processing(stage)
ready ──reindex──▶ processing(parse | chunk)：旧版本照常提供检索，直到新版本收尾
任意 ──delete──▶ deleting ──purge──▶ 行删除
```

### 6.2 认领与提交（`ingest/stages.py`）

```sql
-- 认领：只在阶段对得上、没有有效租约时成功
UPDATE kb_document
SET lease_token = :token, lease_until = now() + :ttl, attempts = attempts + 1, updated_at = now()
WHERE id = :id AND status = 'processing' AND stage = :stage
  AND (lease_until IS NULL OR lease_until < now())
RETURNING …;

-- 提交：凭令牌推进阶段；影响 0 行，说明租约已被别人拿走，放弃后续动作
UPDATE kb_document
SET stage = :next_stage, lease_token = NULL, lease_until = NULL, attempts = 0, updated_at = now()
WHERE id = :id AND lease_token = :token;
```

- **认领失败**：直接返回。这时阶段已经变了，或者别人正在做，重复投递不会出错。
- **长任务续租**：每处理完一批，延长 `lease_until`。租约时长为 `KNOWLEDGE_LEASE_SECONDS = 300`。
- **先提交、再投递**：提交事务之后才投递下一阶段的任务。
  - 进程在两步之间崩溃时，由巡检补投。
  - 接口里需要投递的写操作，也是先写库和审计，然后 `await session.commit()`，最后才投递。
  - 投递失败只记日志，不报错。
- **失败**：在同一个凭令牌的 UPDATE 里，把 `status` 设为 failed，写入 `error_code`、`error_detail`，阶段保持不变。
- **可重试的错误**：上游 429、5xx、超时、对象存储暂时不可用。按 BaseTask 的退避最多重试 3 次，用完之后才失败。

### 6.3 各阶段

| 阶段 | 任务 | 队列 | 做法 |
| --- | --- | --- | --- |
| parse | `app.knowledge.tasks.parse_document` | ingest-parse | 下载原文件，核对 sha256 和大小。跑插件，再跑 `decide`；开了图片理解时存图、放 FIGURE 块（knowledge-figures-v1.md 第 1 节）。需要 OCR 时写 `local.json`，进入 ocr 阶段；否则写 `blocks.json` 和 `content.md`，有 FIGURE 块进入 figure 阶段，没有进入 chunk 阶段 |
| ocr | `ocr_submit_document`、`ocr_poll_document` | ingest-ocr | 见第 4.5 节 |
| figure | `app.knowledge.tasks.describe_figures` | ingest-ocr | 调视觉模型描述图片，写 `figures.json`，进入 chunk 阶段；见 knowledge-figures-v1.md 第 5 节。chunk 阶段把描述插回 FIGURE 块的位置，并重写 `content.md` |
| chunk | `app.knowledge.tasks.chunk_document` | ingest-parse | `build_version = active_version + 1`。清洗原文、插回图片描述（knowledge-figures-v1.md 第 6 节）、分段、套用手工修改（knowledge-admin-v2.md 第 4 节）、分块、拼 tsv；然后在一个事务里删掉这个版本可能残留的段落和分块，分批写入（`enabled=false`），进入 embed 阶段 |
| embed | `app.knowledge.tasks.embed_document` | ingest-embed | 每一批都重新读写集合。对其中每个空间，用 `missing_chunks` 取这个文档本版本缺向量的分块；每批 64 条调一次网关，再用 `write_vectors` 写入。每次任务最多处理 512 条，处理不完就重新投递自己。全部补齐后进入收尾 |
| 收尾 | 在 embed 任务里完成 | — | 见下 |

**收尾**（`finalize.py`），在一个事务里完成：

1. 锁住文档行（FOR UPDATE）。
2. 重新读写集合。只要还有空间缺向量，就回到 embed 阶段。
3. 删除旧版本的段落；它的分块和向量随之级联删除。
4. 把新版本的分块和向量的 `enabled` 设为文档的 `enabled`。
5. `active_version = build_version`，`build_version = NULL`，`status = ready`，`stage = NULL`。

提交之后，用独立的短事务刷新 `knowledge_base.chunk_count`、`document_count`。刷新函数在 `app/knowledge/counts.py`，接口和 worker 共用：

- worker：收尾、`purge_document`、巡检清过期上传之后，调 `refresh_kb_counts(factory, kb_ids)`；
- 接口：新建上传、启用、停用、删除文档之后，调 `refresh_kb_counts_after_commit(session, kb_id)`，先提交请求事务放掉文档锁，再另起事务刷新；
- 不能在持有文档锁的事务里刷新：先锁文档再锁知识库，会和先锁知识库的写向量事务死锁。

### 6.4 文档操作

| 操作 | 做法 |
| --- | --- |
| 启用 / 停用 | 锁住文档行，把当前 `active_version` 的分块和向量（所有分区）一起改 `enabled` |
| 重试 | 只有 failed 状态可以：`status = processing`，阶段不变 |
| 重建 | 只有 ready 状态可以。`reparse=false` 从 chunk 阶段开始（知识库改了分块策略时用），`reparse=true` 从 parse 阶段开始 |
| 删除 | `status = deleting`，交给 `purge_document`：先删分块（分批，级联删向量），再删段落、对象存储前缀，最后删除文档行 |
| 删除知识库 | `status = deleting`，交给 `purge_knowledge_base`：<br>1. 逐个文档按上面的办法清理；<br>2. 在同一事务里调用 IAM `GrantStore.delete_resource_grants`；<br>3. 删除知识库行 |
| 术语变更 | 增删术语时 `term_version + 1`，交给 `retokenize_knowledge_base`（ingest-parse 队列），把 `term_version` 落后的分块按批重算 tsv，不调模型 |

### 6.5 巡检（`ingest/reconcile.py`，beat 每 60 秒调用 `app.knowledge.tasks.reconcile_ingest`）

满足条件就补投，每轮最多处理 200 条：

| 条件 | 补投 |
| --- | --- |
| processing，租约为空或已过期，且 `updated_at` 早于 2 分钟前 | 补投对应阶段的任务 |
| deleting，且 `updated_at` 早于 2 分钟前 | `purge_document` |
| uploading，创建时间超过上传链接有效期再加 1 小时 | 直接删掉文档行和对象。完成上传接口只接受「有效期 + 30 分钟」以内的调用（`UPLOAD_COMPLETE_GRACE`），之后返回 409 `DOCUMENT_STATE_CONFLICT`，免得巡检刚删完对象、文档又被转进解析 |
| 知识库为 deleting | `purge_knowledge_base` |

## 7 向量写入与缺失查询（`app/knowledge/vectors/`，骨架）

```python
@dataclass(frozen=True, slots=True)
class SpaceLayout:
    space_id: int; dims: int; vector_type: Literal["vector", "halfvec"]

@dataclass(frozen=True, slots=True)
class ChunkToEmbed:
    chunk_id: UUID; document_id: UUID; content_sha: str; text: str   # text 就是 embed_text 的结果

async def ensure_space_partition(session: AsyncSession, layout: SpaceLayout) -> None
async def missing_chunks(session, *, kb_id: UUID, space_id: int, document_id: UUID | None = None,
                         doc_version: int | None = None, after_id: UUID | None = None,
                         serving_only: bool = False, limit: int) -> list[ChunkToEmbed]
async def write_vectors(session, *, kb_id: UUID, layout: SpaceLayout,
                        items: Sequence[tuple[ChunkToEmbed, Sequence[float]]]) -> int
async def delete_space_vectors(session, *, kb_id: UUID, space_id: int, limit: int) -> int
async def set_document_vectors_enabled(session, *, document_id: UUID, doc_version: int, enabled: bool) -> None
```

**`missing_chunks`**：

- 用反连接找缺向量的分块：在本空间分区里，没有 `chunk_id` 相同、`content_sha` 也相同的行。
- 按 `id` 升序排列，`after_id` 用作游标。
- 结果里带上标题路径，用来拼 `text`。
- `serving_only=True` 时只看在服务的分块：文档不在删除中，且分块属于文档当前的 `active_version`（停用的也算）。换模型的回填和完整性校验用它；入库的向量化阶段按 `document_id` + `doc_version` 取，不用它。

**`write_vectors`**，在一个事务里依次做三步：

1. 锁住知识库行（FOR SHARE）。这个空间已经不在写集合里时，返回 0，什么都不写。
2. 按 id 顺序锁住涉及的文档行（FOR SHARE）。
3. 执行下面这条写入，条件是分块还在、`content_sha` 一致。写父表，由 PG 路由到分区：

   ```sql
   INSERT INTO kb_chunk_vector (chunk_id, space_id, kb_id, document_id, enabled, content_sha, embedding)
   SELECT c.id, :space_id, c.kb_id, c.document_id, c.enabled, c.content_sha, CAST(v.emb AS vector)
   FROM unnest(CAST(:ids AS uuid[]), CAST(:shas AS text[]), CAST(:embs AS text[])) AS v(id, sha, emb)
   JOIN kb_chunk c ON c.id = v.id AND c.content_sha = v.sha AND c.kb_id = :kb_id
   ON CONFLICT (chunk_id, space_id) DO UPDATE
     SET embedding = EXCLUDED.embedding, content_sha = EXCLUDED.content_sha, enabled = EXCLUDED.enabled;
   ```

维度和空间不一致时 `write_vectors` 抛 `ValueError`。

**`delete_space_vectors`**：空间还在写集合里（当前、待切换、上一个）时拒绝，返回 0；否则最多删 `limit` 行，返回删除数，调用方循环到 0 为止。

**`set_document_vectors_enabled`**：同时改 `kb_chunk` 和所有分区里这个文档本版本的向量行。调用方先锁住文档行（FOR UPDATE）。

**加锁规则**，保证不会死锁：

- 写向量：先锁知识库（共享），再锁文档（共享）。
- 知识库级的变更（迁移的开始、取消、切换、回滚、退役）：只锁知识库（排他）。
- 文档级的变更（收尾、启用、停用、删除）：只锁文档（排他）。

**其他约定**：

- 向量按 pgvector 的文本格式传，如 `[0.1,0.2]`，每个分量写成 `format(x, ".8g")`。不使用 `register_vector`，因为它每调一次泄漏 8 个类。
- 返回的维度必须等于空间维度，网关已经校验过。

## 8 检索（K3）

### 8.1 入口（`retrieval/service.py`）

```python
@dataclass(frozen=True, slots=True)
class RetrievalRequest:
    kb_ids: tuple[UUID, ...]
    query: str
    options: RetrievalOptions | None = None
    attribution: AttributionContext = field(default_factory=AttributionContext)

@dataclass(frozen=True, slots=True)
class RetrievedParagraph:
    paragraph_id: UUID; kb_id: UUID; document_id: UUID; document_name: str
    title_path: tuple[str, ...]; content: str; page_start: int | None; page_end: int | None
    chunk_ids: tuple[UUID, ...]; rrf_score: float; rerank_score: float | None
    vector_distance: float | None; token_count: int
    content_sha: str               # 段落正文哈希（text.paragraph_sha），评测按它匹配

@dataclass(frozen=True, slots=True)
class RetrievalResult:
    paragraphs: tuple[RetrievedParagraph, ...]
    trace: RetrievalTrace          # retrieval/trace.py，可以序列化成 JSON

class RetrievalService:
    def __init__(self, session: AsyncSession, model_hub: ModelHubPort, settings: Settings) -> None
    async def retrieve(self, request: RetrievalRequest, *,
                       space_override: Mapping[UUID, int] | None = None) -> RetrievalResult
```

- 权限由调用方负责：命中测试要求 `view`；运行时用快照和用户可检索范围的交集。
- `space_override` 只给评测用，用来指定某个库用哪个空间检索，不对接口开放。
- 本模块只读，SQL 自己写，不 import `ingest`。

### 8.2 步骤

1. **定范围**：读出 `status='active'` 的知识库，按服务空间分组（有 `space_override` 时按它分组），合并检索参数（第 8.4 节）。
2. **查询向量**：每个空间调一次 `model_hub.embed(input_kind=QUERY)`，各空间**并发**；网关自带查询向量缓存。空间布局通过 `get_embedding_space` 取得，按空间 id 在进程内缓存，因为空间创建后不可修改。
   - 模型中心的门面绑在调用方的会话上，网关在目录缓存未命中时用它读库，同一个 AsyncSession 又不能并发用。第二轮（T1）改成由 `SqlAlchemyModelHubRepository` 自己串行：凡是用到这个会话的地方都先拿仓储里的 `asyncio.Lock`，只锁读库那一小段，HTTP 调用不在锁里。
   - 不改成「读目录另开短会话」：那样看不到同一事务里还没提交的目录改动，每次缓存未命中也要多占一个连接。
   - 调用方自己的 SQL 不能和模型中心调用同时用同一个会话：检索在并发取查询向量期间不碰会话，评测的每条用例用 `isolated()` 另开的会话。
   - 仓储里用会话的地方收口到 `_by_pk`、`_one_or_none`、`_all`、`_persist` 四个辅助方法，ORM 行在锁里转成快照；没有会话工厂时，计量和冷却的写入也在锁里走调用方会话。
   - 唯一不经过这把锁的是后台管理的审计（`audit_session` 上同步的 `session.add`，没有 await），只有后台写和网关调用在同一个门面上并发时才会交错，目前没有这种用法。
   - 测试：集成测试要用 NullPool 才能稳定复现会话并发错误。会话已经拿到连接时，psycopg 会在同一个连接上把并发执行排队，重叠也不一定报错；会话正在建连接时有并发调用进来，才会报错。
3. **分词**：`build_tsquery(query, 各库术语的并集)`。
4. **一条 SQL 取回各路候选**：每个空间一个向量 CTE，再加一个关键词 CTE。
   - 距离阈值写在 CTE 外面。
   - 这个空间涉及的知识库 `chunk_count` 之和小于 `KNOWLEDGE_EXACT_SCAN_THRESHOLD = 10000` 时，CTE 里改按「距离表达式 + 0」排序。这样走不了 HNSW，就成了精确扫描：小库在大分区里经 HNSW 过滤，可能凑不够候选数。

   ```sql
   SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true),
          set_config('hnsw.ef_search', :ef_search, true),
          set_config('hnsw.max_scan_tuples', :max_scan_tuples, true);
   WITH v1 AS MATERIALIZED (
     SELECT chunk_id,
            CAST(embedding AS vector(1024)) <=> CAST(:q1 AS vector(1024)) AS dist
     FROM kb_chunk_vector
     WHERE space_id = 1 AND kb_id = ANY(:kb_ids_1) AND enabled
     ORDER BY CAST(embedding AS vector(1024)) <=> CAST(:q1 AS vector(1024))
     -- 精确扫描时整条距离表达式再加 0：同一层 SELECT 的别名不能放进表达式
     LIMIT :n
   ),
   kw AS MATERIALIZED (
     SELECT c.id AS chunk_id, ts_rank_cd(c.tsv, q.q) AS score
     FROM kb_chunk c, (SELECT CAST(:tsq AS tsquery) AS q) q
     WHERE c.kb_id = ANY(:kb_ids_all) AND c.enabled AND c.tsv @@ q.q
     ORDER BY score DESC
     LIMIT :n
   )
   SELECT 'v:1' AS route, chunk_id, dist AS score FROM v1 WHERE dist <= :max_dist
   UNION ALL
   SELECT 'kw', chunk_id, score FROM kw;
   ```

   - 向量表达式用 `vectors.cosine_distance(layout, 列, "q1")` 拼（SQLAlchemy Core），和分区索引的表达式逐字一致；精确扫描时写 `.order_by(distance + 0)`，传距离表达式本身，不传别名。
   - 外层不排序：UNION ALL 的输出顺序没有保证（比如并行 Append）。Python 按 route 分组后，向量路按 `dist` 升序、关键词路按 `score` 降序各自排出名次，并列时按 `chunk_id`。这样也不用为 PG17 的排序消除再写外层的 `+ 0`。

   `set_config` 单独执行，放在同一个事务里，第三个参数为 true，表示只在本事务内生效。
5. **融合**：在 Python 里算 RRF，`score(c) = Σ_route w_route / (rrf_k + rank_route(c))`，名次从 1 开始。所有向量路共用 `vector_weight`，关键词路用 `keyword_weight`。
6. **取详情**：取融合后的前 `rerank_candidates` 条，一次查询把分块、段落、文档名都取出来。
7. **重排**：
   - 文档文本为 `embed_text(title_path, chunk.content)`，按 token 估算截断到 3500，查询同样截断到 3500。
   - `rerank_model_or_route` 的取值优先级：本次调用的参数 > 所有库都相同的设置 > 配置默认值；都为空就不重排。
   - 失败时（包括超时）退回 RRF 的顺序，执行详情里记 `rerank.degraded = "error"`。
   - 有 `rerank_threshold` 时，丢掉分数低于阈值的候选。
8. **组装**：
   - 按段落去重，保留分数最高的分块；分数先比重排分，没有重排时比 RRF 分。
   - 取前 `top_n` 个段落，再按 `token_budget` 截断：从高分往下累加段落的 `token_count`。
   - 正文返回段落正文。
9. **降级**：
   - 某个空间的查询向量失败时，跳过它的向量路，执行详情里记下原因；
   - 关键词为空时，跳过关键词路；
   - 所有路都没有结果时，返回空结果，不报错。

### 8.3 执行详情 `RetrievalTrace`

```json
{"query_terms": ["安装", "步骤"],
 "options": {"top_n": 5, "candidates_per_route": 50, "rerank_candidates": 40, "rrf_k": 60, "…": "…"},
 "routes": [{"route": "v:1", "space_id": 1, "kb_ids": ["…"], "exact_scan": false,
             "candidates": 50, "embed_ms": 41.2, "sql_ms": 18.3, "error": null},
            {"route": "kw", "candidates": 37, "error": null}],
 "rerank": {"model_or_route": "@rerank", "resolved_model": "qwen3-rerank", "candidates": 40,
            "ms": 120.5, "degraded": null},
 "candidates": [{"chunk_id": "…", "paragraph_id": "…", "ranks": {"v:1": 3, "kw": 1},
                 "rrf": 0.0325, "rerank": 0.91}],
 "total_ms": 230.1}
```

`candidates` 只记参与重排的那些条。执行详情里不放分块正文和查询向量。

### 8.4 参数（`schemas/common.py`，骨架）

```python
class RetrievalDefaults(BaseSchema):          # 知识库级默认值
    top_n: int = Field(5, ge=1, le=20)
    candidates_per_route: int = Field(50, ge=10, le=200)
    rerank_candidates: int = Field(40, ge=5, le=100)
    rrf_k: int = Field(60, ge=1, le=200)
    vector_weight: float = Field(1.0, ge=0, le=5)
    keyword_weight: float = Field(1.0, ge=0, le=5)
    rerank_threshold: float | None = Field(None, ge=0, le=1)
    max_vector_distance: float | None = Field(None, gt=0, le=2)
    token_budget: int = Field(3000, ge=200, le=32000)

class RetrievalOptions(BaseSchema):           # 单次调用的覆盖值，字段都可以为空
    top_n: int | None; …同上…; rerank_model_or_route: str | None; rerank: bool = True
```

合并顺序：本次调用的覆盖值 > 第一个库的默认值 > 代码默认值。实际用到的值写进执行详情。

### 8.5 评测（`retrieval/evaluation.py`，K3；第 9 节会用到）

```python
@dataclass(frozen=True, slots=True)
class EvalCaseRecord:
    id: UUID; question: str; expected_paragraph_ids: tuple[UUID, ...]
    expected_paragraph_shas: tuple[str, ...]   # 和 ids 一一对应，评测按它匹配

@dataclass(frozen=True, slots=True)
class EvalReport:
    space_id: int; case_count: int; evaluated_count: int
    recall_at_5: float; mrr: float; vector_recall_at_5: float
    stale_case_ids: tuple[UUID, ...]; per_case: tuple[CaseResult, ...]
    def dump(self) -> dict[str, Any]: ...

async def load_eval_cases(session: AsyncSession, kb_id: UUID) -> list[EvalCaseRecord]
async def evaluate(service: RetrievalService, *, kb_id: UUID, cases: Sequence[EvalCaseRecord],
                   space_id: int | None = None, options: RetrievalOptions | None = None) -> EvalReport
```

- **Recall@5**：对每条用例算「前 5 个段落里命中的期望段落数 / 期望段落数」，再求平均。
- **MRR**：第一个命中段落在前 10 名中的名次取倒数，没命中记 0。
- **vector_recall_at_5**：只看向量路的前 5 名，用来诊断模型本身的效果。
- **命中的判定**：检索结果里段落的 `content_sha` 属于期望集合就算命中（按 sha 去重）；检索明细里带上段落的 `content_sha`，评测不用再查库。
- **失效用例**：期望段落的 `content_sha` 在在服务的段落里都找不到的用例不参与计算；部分找不到时，只按还在的那些算。
- **执行方式**：最多 4 条用例并发；评测时不按 token 预算截断。

**评测作业**（第二轮 T3，`eval_runs.py`、`eval_tasks.py`）：评测接口不再同步执行，改成作业，表见第 2.9 节。换模型的校验（第 9 节）仍在自己的任务里直接调 `evaluate`，不走作业。

1. **提交**（`POST /{kb_id}/eval-runs`，请求事务内）：
   - 知识库在删除中返回 409 `KNOWLEDGE_BASE_DELETING`；一条用例都没有返回 409 `EVAL_CASES_EMPTY`（用例全部失效要跑了才知道，记在作业上）；
   - 插入 `queued` 行；已有未结束的作业时，部分唯一索引冲突，返回 409 `EVAL_RUN_ACTIVE`，detail 里带它的 id；
   - 删掉这个库更早的、已结束的作业，只留最近 20 条；
   - 记审计 `knowledge.eval.run`；
   - 提交事务后投递 `run_eval_job(run_id)`，返回 202 `EvalRunOut`。投递失败不报错，由巡检补投。
2. **执行**（`app.knowledge.tasks.run_eval_job`，默认队列）：
   - 认领：一条带条件的 UPDATE，`status='queued'`，或 `running` 且租约已过期，并且 `attempts < 3`，置为 `running`、`attempts + 1`、新的租约令牌；租约 30 分钟（`EVAL_RUN_LEASE`），任务软超时 20 分钟。认领不到就直接返回。
   - 知识库已经不在、或在删除中：作业记 `failed`，`error_code = KNOWLEDGE_BASE_DELETING`。
   - 在 worker 的会话上建 `RetrievalService`，调 `evaluate`；归因同第 0 节（`knowledge_attribution(requested_by)`）。
   - 成功：凭租约令牌在一个事务里写 `succeeded`、`report`、`finished_at`，并写知识库的 `last_eval`（内容同以前，`ran_by` 为提交人；不加 version、不动 updated_at）。`evaluated_count = 0` 时记 `failed`、`EVAL_CASES_EMPTY`，不重试，也不写 `last_eval`。
   - 出错（单路失败不算，那是降级，记在 `per_case.errors`）：还没到 3 次就放回 `queued`、清租约，延迟 30 秒重投；到了 3 次记 `failed`、`EVAL_FAILED`。
3. **巡检**（`app.knowledge.tasks.reconcile_eval_runs`，beat 每 60 秒，默认队列，每轮最多 200 条）：
   - `queued` 且 `updated_at` 早于 2 分钟前：补投；
   - `running` 且租约已过期、`updated_at` 也早于 2 分钟前（免得队列积压时每分钟重复补投）：`attempts < 3` 的补投（认领条件会接住），否则记 `failed`、`EVAL_FAILED`。
   - 实现要点：
     - 成功收尾在同一事务里先 `UPDATE knowledge_base … WHERE status='active'`，再凭令牌写作业行，令牌对不上整个回滚。加锁顺序和删库一致。
     - 任务用 `register_task(soft_time_limit=1200, time_limit=1320)`：硬超时短于 30 分钟的租约。
     - `evaluate(…, attribution=)` 由作业传 `knowledge_attribution(requested_by)`，计量记在提交人名下。
     - 状态枚举 `EvalRunStatus` 在 `enums.py`；options 按 `exclude_unset` 存。
     - 异常只记日志，表上不另设 `error_detail`。
4. **查询**：`GET /{kb_id}/eval-runs` 按创建时间倒序，每条只带指标；`GET /{kb_id}/eval-runs/{run_id}` 带完整报告（含 `per_case`）。都要求 view。

## 9 换向量模型（K4）

### 9.1 状态机（`spaces/state.py`，纯函数）

```text
preparing ─▶ backfilling ─▶ verifying ─▶ ready ─switch─▶ switched ─(保留期到 / 提前退役)─▶ retired
                 ▲  │            │          │               │
                 └──┴─(补扫)◀────┘          │               └─rollback─▶ rolled_back ─▶ retired
   failed ◀─(向量化重试用完)─ backfilling     │
   failed ◀─(评测连续出错 3 次)─ verifying     │
   failed ─retry─▶ backfilling                │
   preparing / backfilling / verifying / ready / failed ─cancel─▶ canceled
```

`state.py` 提供 `allowed(status, action) -> bool` 和 `next_status(status, event)`。不合法的转换抛 `conflict("SPACE_MIGRATION_STATE", …)`。

校验的尝试次数记在 `eval_report` 的 `{"attempts": n}` 里，每次认领就计一次，崩溃后由巡检补投的那几次也算。评测器抛错时，次数没用完就放掉租约，过 60 秒 × n 后重投；用完 `VERIFY_MAX_ATTEMPTS = 3` 次就置为 failed，`error_code=EVAL_FAILED`，`error_detail` 只写错误类型或网关的错误码加标题。回填进入新一轮校验时清空计数，retry 后从 0 开始。

### 9.2 各动作

所有动作都先锁知识库行（FOR UPDATE），再锁迁移行（FOR UPDATE）。

| 动作 | 前置条件 | 做法 |
| --- | --- | --- |
| 发起 `start` | 知识库为 active；没有未结束的迁移，且 `pending_space_id`、`previous_space_id` 都为空；目标空间存在，且不等于当前空间 | `ensure_space_partition` → 插入迁移行（状态 preparing，记下 `total_chunks`）→ 设置 `pending_space_id` → 提交 → 投递回填任务 |
| 回填 `embed_backfill_batch` | preparing、backfilling | 凭租约执行，状态置为 backfilling。用 `missing_chunks(after_id=游标, serving_only=True, limit=512)` 取一批，每 64 条向量化一次，再写入，然后推进游标和 `done_chunks`。取到不足一批时：本轮没写任何东西，就进入 verifying；否则清空游标，`sweep_round + 1`，继续下一轮补扫。每批任务结束后重新投递自己。向量化的重试用完后，状态变为 failed |
| 校验 `verify_space_migration` | verifying | 先查完整性：全库**在服务的分块**（文档不在删除中、分块属于文档当前的 `active_version`，停用的也算）在目标空间里都要有向量，且 `content_sha` 一致；有缺失就回到 backfilling。首次入库就失败的文档没有可服务的版本，不挡切换；入库中的新版本由写集合保证写进目标空间。<br>完整后，有评测集就对新旧两个空间各跑一次 `evaluate`，参数相同。两项指标的下降都不超过 0.02 时 `eval_passed=true`；没有评测集时为 null。<br>结果写入 `eval_report`，状态变为 ready。`auto_switch` 为真且 `eval_passed=true` 时，接着自动切换 |
| 切换 `switch` | ready | `eval_passed=false` 时必须填 `force_reason`，否则返回 409 `EVAL_FORCE_REASON_REQUIRED`。然后执行下面那条带条件的 UPDATE：影响 0 行，就把状态退回 backfilling，并返回 409 `SPACE_MIGRATION_INCOMPLETE`（用 `problem_response`，事务照常提交）。成功时：状态 switched，`retire_after = now() + 保留天数` |
| 回滚 `rollback` | switched | 用同样的完整性条件，把服务空间切回旧空间，`previous_space_id = 新空间`；状态 rolled_back，`retire_after` 重新计时 |
| 退役 `retire` | switched、rolled_back，且到了 `retire_after`，或者由接口提前触发 | `previous_space_id = NULL`，状态 retired，记下 `finished_at`，投递 `purge_space_vectors(kb, 旧空间)`：每批删 5000 行，删完为止 |
| 取消 `cancel` | preparing、backfilling、verifying、ready、failed | `pending_space_id = NULL`，状态 canceled，投递 `purge_space_vectors(kb, 目标空间)` |
| 重试 `retry` | failed | 状态退回 backfilling，投递回填任务。已经写好的向量都保留，反连接会跳过它们 |

切换用的 UPDATE：

```sql
UPDATE knowledge_base kb
SET space_id = :to, previous_space_id = :from, pending_space_id = NULL, updated_at = now()
WHERE kb.id = :kb AND kb.space_id = :from AND kb.pending_space_id = :to
  AND NOT EXISTS (
    SELECT 1 FROM kb_chunk c
    JOIN kb_document d ON d.id = c.document_id
    WHERE c.kb_id = :kb
      AND d.status <> 'deleting' AND c.doc_version = d.active_version   -- 只看在服务的分块
      AND NOT EXISTS (SELECT 1 FROM kb_chunk_vector v
                      WHERE v.space_id = :to AND v.chunk_id = c.id
                        AND v.content_sha = c.content_sha));
```

**为什么无损**：

- 从发起到退役，目标空间一直在写集合里：先是 pending，切换后成为服务空间。旧空间在退役之前也一直在写集合里。
- 所以迁移期间新入库的文档两边都会写，迁移之前就有的分块由回填补齐。
- 切换时还要再查一次完整性。新空间要是缺了什么，就回到回填，不会带着缺口切过去。

### 9.3 定时任务

`app.knowledge.tasks.reconcile_space_migrations` 每分钟一次：

- preparing、backfilling、verifying 状态下，租约过期、而且 2 分钟内没有更新的，补投对应的任务；
- 到期该退役的，执行退役；
- 清理兜底：已结束的迁移（retired、canceled）两侧的空间，已不在写集合里、库是 active、这个库在那里还有向量（`EXISTS`）的，补投清理任务。每轮最多 200 个；用迁移行的 `updated_at` 做 10 分钟冷却，补投前先刷新它。清理任务续投自己时也刷新，算作「还在跑」。真正删除时 `delete_space_vectors` 会在锁住知识库行后再查一次写集合。

## 10 模型中心的改动

| 内容 | 归属 |
| --- | --- |
| `ModelHubService.get_embedding_space(space_id) -> EmbeddingSpaceOut \| None` | 骨架 |
| `EmbeddingSpaceCreateIn` 校验：`vector` 不超过 2000 维，`halfvec` 不超过 4000 维 | 骨架 |
| `ModelHubDeps`（跨请求共享的依赖，`from_app_state(state)` 从 app.state 读）和 `build_model_hub_service(deps, db_session)`。worker 进程各自构造一份 | 骨架 |
| `ProtocolKind.BAIDU_DOC_PARSE`、`AuthType.BAIDU_AIP`，作业结构，门面上的两个作业方法（先委托给 `doc_jobs.DocumentParseJobRunner`） | 骨架 |
| 百度驱动、令牌、作业编排、预设、契约测试 | M1 |
| import-linter：把 `doc_jobs` 加进 model_hub 分层契约的 `gateway` 层，并加进「不许绕过 service」契约的禁止列表 | 骨架 |

`gateway.py` 已经超过 500 行（已在基线里），新的编排写在 `doc_jobs.py`，不要再往 `gateway.py` 里加。

第二轮：

| 内容 | 归属 |
| --- | --- |
| `SqlAlchemyModelHubRepository` 用会话前先拿自己的 `asyncio.Lock`，同一门面上的网关调用可以并发（第 8.2 节） | T1 |
| 冷却按 `cooldown_scope` 分凭据级和（凭据，模型）级（第 4.5 节） | T2 |

## 11 接口清单

统一约定：

- 前缀 `/api/admin/v1/knowledge-bases`。
- 错误用 RFC 9457。
- 列表用 `CursorPage`，`limit` 取 1–100，默认 20。
- `my_actions` 是当前登录人在这个知识库上能做的动作。
- 资源守卫用 `require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", 动作)`。详情 `GET /{kb_id}` 例外，用 `require_listed_resource`：有任一动作就给，只有 `knowledge.manage_any` 的人也要能打开详情页去授权、删除。

### 11.1 知识库（K2）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `` | 登录；按 `visible_condition`（管理列表口径）过滤 | q（匹配名称）、cursor、limit | `CursorPage[KnowledgeBaseOut]` |
| POST | `` | `knowledge.create` | `KnowledgeBaseCreateIn{name, description?, space_id, parse_mode?, allow_external_parse?, ocr_model_or_route?, rerank_model_or_route?, figure_mode?, figure_model_or_route?, figure_max_per_document?, chunk_policy?, retrieval_defaults?, access_controlled?}` | 201 `KnowledgeBaseOut` |
| GET | `/model-defaults` | 登录 | — | `KbModelDefaultsOut{ocr, rerank, figure}`：配置项 `KNOWLEDGE_*_DEFAULT_ROUTE` 配没配。路径要排在 `/{kb_id}` 之前 |
| GET | `/{kb_id}` | 任一动作 | — | `KnowledgeBaseOut`，和列表里的一项相同 |
| PATCH | `/{kb_id}` | edit | `KnowledgeBaseUpdateIn`：除 space_id 外的可改字段 | `KnowledgeBaseOut` |
| DELETE | `/{kb_id}` | delete | — | 202 |
| POST | `/{kb_id}/reindex` | edit | `{reparse: bool = false}` | 202 `{queued: int}` |

`KnowledgeBaseOut` 包含：

- 基本信息：id、name、description、owner_id、status；
- 空间：space_id、pending_space_id、previous_space_id；
- 解析与检索设置：parse_mode、allow_external_parse、ocr_model_or_route、rerank_model_or_route、chunk_policy、retrieval_defaults、access_controlled；
- 图片理解设置：figure_mode、figure_model_or_route、figure_max_per_document；
- 统计：document_count、chunk_count；
- 时间：created_at、updated_at；
- my_actions。

### 11.2 文档（K2）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| POST | `/{kb_id}/documents/uploads` | edit | `UploadCreateIn{filename, size_bytes, sha256, mime_type?}` | 201 `UploadCreatedOut{document, upload{url, fields, expires_at}}`；同库已有相同 sha256 时返回 409 `DOCUMENT_DUPLICATE`，detail 里带已有文档的 id |
| POST | `/{kb_id}/documents/{document_id}/complete` | edit | — | `DocumentOut`。对象不存在或大小不符时返回 409 `UPLOAD_INCOMPLETE` |
| GET | `/{kb_id}/documents` | view | status、q、cursor、limit | `CursorPage[DocumentOut]` |
| GET | `/{kb_id}/documents/{document_id}` | view | — | `DocumentDetailOut`（加上 parse_report、paragraph_count、chunk_count） |
| GET | `/{kb_id}/documents/{document_id}/paragraphs` | view | cursor、limit | `CursorPage[ParagraphOut]` |
| POST | `/{kb_id}/documents/{document_id}/retry` | edit | — | `DocumentOut` |
| POST | `/{kb_id}/documents/{document_id}/reindex` | edit | `{reparse: bool = false}` | `DocumentOut` |
| POST | `/{kb_id}/documents/{document_id}/enable`、`/disable` | edit | — | `DocumentOut` |
| DELETE | `/{kb_id}/documents/{document_id}` | edit | — | 202 |

上传规则：

- 扩展名必须在 `UPLOAD_EXTENSIONS` 里（与 `supported_extensions()` 一致）；
- 大小不超过 `KNOWLEDGE_UPLOAD_MAX_BYTES`；
- 预签名 POST 带 `content-length-range` 条件，上限就是声明的大小；
- 文档在 `uploading` 状态下建行。

### 11.3 术语（K2）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/{kb_id}/terms` | view | cursor、limit | `CursorPage[TermOut]` |
| POST | `/{kb_id}/terms` | edit | `{terms: list[str]}`，1 到 200 个 | `list[TermOut]`：新增的项，已有的跳过 |
| DELETE | `/{kb_id}/terms/{term_id}` | edit | — | 204 |

### 11.4 命中测试与评测（K3）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| POST | `/{kb_id}/hit-test` | view | `HitTestIn{query (≤500), options?: RetrievalOptions}`，空串或纯空白由服务层返回 400 `QUERY_EMPTY` | `HitTestOut{results: HitOut[], trace}` |
| GET | `/{kb_id}/eval-cases` | view | cursor、limit | `CursorPage[EvalCaseOut]`（带 `stale_paragraph_ids`） |
| POST | `/{kb_id}/eval-cases` | edit | `EvalCaseIn{question, expected_paragraph_ids}` | 201 `EvalCaseOut` |
| PUT | `/{kb_id}/eval-cases/{case_id}` | edit | `EvalCaseIn` | `EvalCaseOut` |
| DELETE | `/{kb_id}/eval-cases/{case_id}` | edit | — | 204 |
| POST | `/{kb_id}/eval-runs` | edit | `{options?: RetrievalOptions}` | 202 `EvalRunOut`；作业在 worker 里执行（第 8.5 节），成功后结果写进 `last_eval` |
| GET | `/{kb_id}/eval-runs` | view | cursor、limit | `CursorPage[EvalRunBriefOut]`：id、status、attempts、error_code、requested_by、`metrics: EvalMetricsOut \| null`（只在成功时有值）、各时间 |
| GET | `/{kb_id}/eval-runs/{run_id}` | view | — | `EvalRunOut`：`EvalRunBriefOut` 加上 options 和完整的 `report: EvalReportOut \| null` |

`EvalReportOut` 继承 `EvalMetricsOut`（space_id、case_count、evaluated_count、recall_at_5、mrr、vector_recall_at_5），另有 stale_case_ids、per_case、ran_at、ran_by。POST 的 operationId 没变，响应从 200 `EvalReportOut` 改成了 202 `EvalRunOut`。

`HitOut` 的字段：

- paragraph_id、document_id、document_name；
- title_path、content、page_start、page_end；
- chunk_ids；
- scores：`{rrf, rerank, vector_distance}`；
- v2 加的 context_before、context_after、matched_questions（knowledge-v2.md 第 2.4 节）；
- matched_chunks：这一段里命中的正文分块的全文，按 chunk_ids 的先后（得分高的在前），关联问法的分块不算（2026-12-22）。命中测试页在段落比一个分块长时先显示命中的那一块，见 knowledge-admin-v2.md 第 5.5 节。

### 11.5 换模型（K4）

| 方法 | 路径 | 守卫 | 请求 | 响应 |
| --- | --- | --- | --- | --- |
| GET | `/{kb_id}/space-migrations` | view | cursor、limit | `CursorPage[MigrationOut]` |
| POST | `/{kb_id}/space-migrations` | edit | `{target_space_id, auto_switch = false}` | 202 `MigrationOut` |
| GET | `/{kb_id}/space-migrations/{migration_id}` | view | — | `MigrationOut` |
| POST | `/{kb_id}/space-migrations/{migration_id}/switch` | edit | `{force_reason?}`，5 到 500 字 | `MigrationOut` |
| POST | `/{kb_id}/space-migrations/{migration_id}/rollback`、`/retire`、`/cancel`、`/retry` | edit | — | `MigrationOut` |

## 12 审计

- **动作名**（category 统一为 `knowledge`）：
  - `knowledge.base.create|update|delete|reindex`；
  - `knowledge.document.upload|complete|retry|reindex|enable|disable|delete`；
  - `knowledge.term.add|remove`；
  - `knowledge.eval_case.create|update|delete`、`knowledge.eval.run`；
  - `knowledge.space_migration.start|switch|rollback|retire|cancel|retry`。
- 资源列：`resource_type=knowledge_base`，`resource_id` 为知识库 id，`resource_name` 为知识库名称。文档和迁移的 id 放进 summary。
- 成功的写操作用 `AuditSink.record`，和业务写在同一个事务里。
- 强制切换时，summary 里带 `forced: true`、`force_reason` 和评测指标。
- summary 里不放文档内容、查询原文、令牌和密钥。
- 命中测试是读操作，不记审计。运行评测会改写知识库的 `last_eval`（界面展示用；换模型的切换判定由第 9 节的校验自己跑评测，不读它），所以提交评测时记 `knowledge.eval.run`，summary 放 `run_id` 和用例数；指标在作业行上，不进审计。worker 里的阶段推进不记审计，记日志。

## 13 错误码（`app/knowledge/errors.py`）

| 码 | HTTP | 场景 |
| --- | --- | --- |
| `DOCUMENT_NOT_FOUND`、`EVAL_CASE_NOT_FOUND`、`TERM_NOT_FOUND`、`SPACE_MIGRATION_NOT_FOUND` | 404 | |
| `EMBEDDING_SPACE_NOT_FOUND` | 400 | 新建或迁移时指定的空间不存在 |
| `FIGURE_REQUIRES_EXTERNAL_PARSE`、`FIGURE_MODEL_REQUIRED`、`FIGURE_MODEL_NOT_VISION` | 400 | 开图片理解时校验（knowledge-figures-v1.md 第 7 节）；更新被拒记一条失败审计 |
| `UNSUPPORTED_FILE_TYPE`、`FILE_TOO_LARGE` | 400 | 上传时校验 |
| `DOCUMENT_DUPLICATE` | 409 | 同库已有相同 sha256 |
| `UPLOAD_INCOMPLETE` | 409 | complete 时对象不存在或大小不符 |
| `DOCUMENT_STATE_CONFLICT` | 409 | 当前状态不允许这个操作 |
| `KNOWLEDGE_BASE_DELETING` | 409 | 知识库正在删除 |
| `SPACE_MIGRATION_ACTIVE`、`SPACE_SAME_AS_CURRENT`、`SPACE_MIGRATION_STATE`、`SPACE_MIGRATION_INCOMPLETE`、`EVAL_FORCE_REASON_REQUIRED` | 409 | 第 9 节。回滚时旧空间缺向量也返回 `SPACE_MIGRATION_INCOMPLETE`，状态不变 |
| `EVAL_CASES_EMPTY` | 409 | 提交评测时一条用例都没有 |
| `EVAL_RUN_ACTIVE` | 409 | 这个库已有未结束的评测作业，detail 里带它的 id |
| `EVAL_RUN_NOT_FOUND` | 404 | |
| `EVAL_CASES_LIMIT` | 409 | 每库最多 100 条用例，建用例时挡住 |
| `EVAL_PARAGRAPH_INVALID` | 400 | 新加的期望段落不属于这个库，或不在服务 |
| `TERM_INVALID`、`QUERY_EMPTY` | 400 | |

写在文档行上的错误码，只给接口和日志看，不抛异常：

- 文件本身：`CHECKSUM_MISMATCH`、`UNSUPPORTED_FILE_TYPE`、`TOO_MANY_PAGES`、`TEXT_TOO_LONG`、`ARCHIVE_BOMB`、`ENCRYPTED_FILE`、`PARSE_FAILED`、`EMPTY_DOCUMENT`；
- OCR：`OCR_REQUIRED`、`OCR_UNAVAILABLE`、`OCR_FAILED`、`OCR_TIMEOUT`；
- 图片理解：`FIGURE_FAILED`（figure 阶段多次中断；存储读写失败照常是 `STORAGE_ERROR`；单张图失败不让文档失败）；
- 其他：`EMBED_FAILED`、`STORAGE_ERROR`。

写在迁移行上的：`EMBED_FAILED`（回填向量化重试用完）、`EVAL_FAILED`（校验时评测连续出错）。

写在评测作业行上的：`EVAL_CASES_EMPTY`（用例全部失效）、`EVAL_FAILED`（3 次都出错）、`KNOWLEDGE_BASE_DELETING`（执行时库已在删除）。

## 14 配置（`app/core/config.py`，前缀 `KNOWLEDGE_`）

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `KNOWLEDGE_UPLOAD_MAX_BYTES` | 209715200 | 200 MiB |
| `KNOWLEDGE_UPLOAD_URL_TTL_SECONDS` | 900 | |
| `KNOWLEDGE_PARSE_MAX_PAGES` | 2000 | |
| `KNOWLEDGE_PARSE_MAX_CHARS` | 10000000 | |
| `KNOWLEDGE_PARSE_MAX_UNZIPPED_BYTES` | 536870912 | |
| `KNOWLEDGE_DEFAULT_ALLOW_EXTERNAL_PARSE` | false | 新建知识库时外发开关的默认值 |
| `KNOWLEDGE_OCR_DEFAULT_ROUTE` | 空 | 例如 `@ocr`：主 paddle-vl-parser，备 unlimited-ocr-parser |
| `KNOWLEDGE_OCR_PAGES_PER_JOB` | 100 | |
| `KNOWLEDGE_OCR_POLL_SECONDS` | 10 | |
| `KNOWLEDGE_OCR_TIMEOUT_SECONDS` | 3600 | |
| `KNOWLEDGE_RERANK_DEFAULT_ROUTE` | 空 | 例如 `@rerank`，指向 qwen3-rerank |
| `KNOWLEDGE_FIGURE_DEFAULT_ROUTE` | 空 | 知识库没填图片理解模型时用它；也为空时开图片理解必须在库上填模型 |
| `KNOWLEDGE_LEASE_SECONDS` | 300 | |
| `KNOWLEDGE_SPACE_RETENTION_DAYS` | 7 | |
| `KNOWLEDGE_EXACT_SCAN_THRESHOLD` | 10000 | |
| `KNOWLEDGE_HNSW_EF_SEARCH` | 100 | |
| `KNOWLEDGE_HNSW_MAX_SCAN_TUPLES` | 20000 | |

## 15 与架构文档的差异（集成时同步改 `docs/architecture.md`）

1. 表名加 `kb_` 前缀；`term_dict` 改名 `kb_term`。
2. `chunk_vector` 的主键改为 `(chunk_id, space_id)`，并增加：外键指向 chunk（级联删除）、`content_sha`、`document_id`。
3. 分块增加 `content_sha`、`doc_version`、`analyzer_version`、`term_version`；`enabled` 默认 false，收尾时才置为 true。
4. tsvector 和 tsquery 在应用里拼成字面量，不用 `to_tsvector('simple', …)`。术语改用前缀树预处理，不再给每个库加载 jieba 词典。
5. 编排改为「租约阶段 + 巡检」，不用 chain / chord。
6. 有文本层的 PDF 用 pypdfium2，不用 Docling。OCR 首批接百度智能云（PaddleOCR-VL 1.8、Unlimited-OCR-2），不接 MinerU。
7. 换模型加了写集合不变式和带条件的切换。评测同时看 Recall@5 和 MRR。
8. RRF 在 Python 里算，以便记录各路名次；两类路可以加权。重排默认取前 40 条。
9. pgvector 镜像钉在 `1.0.0-pg17`，增加 `btree_gin` 扩展。
10. 知识库增加 `parse_mode`、`ocr_model_or_route`、`rerank_model_or_route`；对象存储增加 `blocks.json` 等文件。

## 16 工程约束（所有 agent）

- **钩子**：
  - 用 Edit 或 Write 改 `.py` 时，会自动跑代码形状检查；被拦下就改代码。
  - 不得修改 `scripts/hooks/`、基线、`.pre-commit-config.yaml`、`.github/workflows/`、`.claude/settings.json`。
  - 不得用 `# noqa`、`# type: ignore` 绕过检查。
  - Celery 任务一律用 `app.core.worker_runtime.register_task` 注册，不直接用 `@shared_task`：装饰器没有类型，直接用就得加 ignore。
- **形状规则**：
  - 文件不超过 500 行，函数不超过 60 行，循环最多嵌套 2 层；
  - 函数体里的数字只能是 0、1、-1、2，其余提成模块常量；
  - `get_`、`list_` 等查询命名的函数不写库；
  - 循环里不能 `await` 名为 session、store、repo、cache、client、redis、storage 的对象的方法，要改成批量；
  - ruff 的复杂度不超过 10，位置参数不超过 4，行宽 100；mypy 为 strict。
- **只检查自己的文件**：在 `backend/` 下逐个文件跑：
  - `uv run ruff check <文件>`、`uv run ruff format <文件>`；
  - `uv run mypy app worker`：别人文件里的错误不要修，写进报告；
  - `uv run pytest <测试文件> -q`；
  - `uv run lint-imports`。
- **测试**：
  - 纯函数写单测（`@pytest.mark.unit`）。
  - 用到 SQL、分区、pgvector 的写集成测试（`@pytest.mark.integration`），夹具用 `tests/integration/conftest.py` 里的；Docker 不可用时自动跳过。
  - 模型中心和对象存储用 `tests/helpers/knowledge_fakes.py` 里的 `FakeModelHub`、`FakeObjectStorage`、`RecordingTaskQueue`。
  - 建测试数据用 `tests/helpers/knowledge_seed.py`。
- **路由测试**：
  - 用 `tests/helpers/knowledge_app.py` 的 `build_knowledge_app(router, pg_session_factory)`：用 SQL 版的 IAM 存储，已经登记好知识库资源解析器，并替换了模型中心、对象存储、队列依赖。
  - 不要改 `app/main.py`。
- **注释与文档字符串**用中文，简短，说明为什么。
- 不做 git 操作，不启动或停止 Docker 等服务。
- 汇报时列出：跑过的测试文件，每项检查各跑了几次，以及需要改别人文件的地方。

## 17 实施顺序与验收

1. **骨架**（主控）：第 1.1 节中标为骨架的全部文件，加上测试替身和夹具。
2. **第一批并行**：K1 解析、K2 入库、K3 检索、K4 换模型、M1 模型中心。
3. **第二批**：K5 OCR 接入。主控负责集成：装配、`make gen-api`、改架构文档、跑全量。

验收：

1. txt、md、docx、xlsx、pptx、有文本层的 PDF、扫描 PDF、图片，都能入库到 ready。其中扫描件和图片要用 OCR 替身，契约测试要回放百度接口。失败后可以按阶段重试。
2. 命中测试返回带引用的段落；执行详情里有各路名次、融合分、重排分、耗时。重排失败时降级为 RRF 顺序。
3. 换模型：一个库从空间 A 换到空间 B，迁移期间持续上传、删除文档，检索不中断。切换后 B 中缺失的向量数为 0，回滚可用。这一条用 `tests/helpers/pg_race.py` 做并发集成测试。
4. 隔离：同一空间里的两个库互相检索不到；停用的文档、删除中的库都检索不到。所有接口都挂了 IAM 守卫，路由覆盖测试通过；只有 `knowledge.manage_any` 的人能删库，但做不了命中测试。
5. 评测：样例知识库跑出 Recall@5 和 MRR 的基线数字。

第二轮（技术债）验收：

1. 并发：同一个门面上并发发起的多次 embed、rerank，HTTP 调用在时间上重叠；目录缓存关掉、并发读库也不报会话并发错误（集成测试）。检索服务里没有模型中心锁。
2. 冷却：同一把凭据挂两个模型，主模型收到 429 或百度额度用尽后，备用模型照常用这把凭据；鉴权失败仍挡住整把凭据；凭据行只在凭据级冷却时写。多进程经 Redis 共享两类冷却。
3. 异步评测：提交返回 202，worker 执行后作业为 `succeeded`、`last_eval` 已写；同库重复提交返回 409；执行中崩溃，租约过期后由巡检补投；3 次出错记 `failed`；删库时作业随库删除。
