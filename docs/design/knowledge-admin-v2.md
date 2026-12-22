# 知识库管理后台补强 v2：修问题、补数值与功能、检索质量能量化

承接 [knowledge-v2.md](knowledge-v2.md)（v2 本身的验收、实现记录和遗留清单在那份文档的「遗留」一节，这里不重复）、[admin-knowledge-v1.md](admin-knowledge-v1.md)、[knowledge-figures-v1.md](knowledge-figures-v1.md)。

范围是规划里知识库这边的三批：

- 第 1 批：会出错的问题、拆超限文件、文案对齐界面规范（第 1 节）；
- 第 4 批：补数值和功能（第 2–5 节）；
- 第 5 批：检索质量能量化（第 6 节）。

用量归属（`AttributionContext` 加知识库、文档、用途）和用量查询的接口由 [model-hub-v2.md](model-hub-v2.md) 定义，名字以那份文档为准；这里只写知识库各调用点填什么（第 1.3 节），以及知识库自己的用量接口怎么转调（第 3.1 节）。

## 0 已定决策

1. **手工修改的继承**（第 4 节）：
   - 段落记下修改之前的内容哈希；
   - 重新分块、重新解析时，源文件里这一段没变（新解析出的段落里有同样的哈希），就沿用手改版本；变了就丢掉手改，解析报告写「n 段手改被源文件覆盖」；
   - 手工新增的段落一律保留，接在源文件段落之后；
   - 手工删除按「改成空」处理：源文件这段没变就保持删除，变了就恢复（待用户确认，见第 10 节第 2 条）；
   - 重新分块、重新解析、全部重建的确认框都写明这条后果。
2. **命中测试的模型**：
   - 只有 `view` 时只能用知识库设置里的模型：请求里带 `rerank_model_or_route` 或 `query_model_or_route` 返回 403 `HIT_TEST_MODEL_OVERRIDE_FORBIDDEN`；
   - 自选模型要 `edit`，M2.1 起还要有这个模型的「使用」授权（iam-v1.md 第 2.9 节），否则 403 `PERMISSION_DENIED`；评测作业、合成评测、生成关联问题里自选模型同样要；
   - 为此知识库设置加「查询改写模型」（`query_model_or_route` 列）和默认开关 `retrieval_defaults.rewrite_query`；`view` 的人打开改写时用库上的模型，库上没配时改写不执行，执行详情里写降级原因 `no_model`。
3. **随智能体运行时接入**（M2.1）：
   - 受控库过滤：运行时检索带上发起人的 Principal，`scope.py` 按「使用」授权求交；
   - 零命中的问题由运行时自动进回流池（`source=runtime`），调试运行不报；低分的还没有自动上报：运行时拿不到 `hit_count`、`top_score`。
4. **库级、文档级的「分块数」统一口径**：`chunk_count` 只数正文分块（`source_type = BODY`），关联问题另计 `question_count`。库级只数提供检索的（`enabled`），文档级数当前在线版本的全部。
5. **命中测试的候选**：执行详情的候选从「进了重排的头部」扩到「全部融合候选，最多 `TRACE_CANDIDATES_MAX = 100` 条」，每条带淘汰原因；候选预览去掉 `paragraph_content`（整段正文），候选透视要看全文时按段落 id 取（第 3.3 节）。这改了 v2 尚未发布的响应字段。
6. **FAQ 批量导入**：支持粘贴表格（从 Excel 复制出来的制表符分隔文本）和 CSV 文件，都在浏览器里解析；不支持 xlsx，避免引入表格库（待用户确认，见第 10 节第 3 条）。
7. **评测趋势**：作业仍只保留最近 20 条（knowledge-v1.md 第 8.5 节），趋势图就画这 20 次。

## 1 第一步：会出错的问题、拆文件、文案

### 1.1 后端（K-B1）

| 问题 | 改法 | 位置 |
| --- | --- | --- |
| 给已有术语补同义词静默失效：`on_conflict_do_nothing` 遇到主词已存在直接返回 `[]` | 请求里带同义词时，主词已存在就把同义词并进去（去重、不含主词、最多 16 个），有变化才 `term_version + 1` 并投递重算词位。响应仍是 `list[TermOut]`，含新建和有变化的术语；全部没变化时返回 `[]` | `terms_service.py` |
| 命中测试只要 `view` 却能自选改写、重排模型 | 守卫后检查 `"edit" in kb.actions`，没有就 403 `HIT_TEST_MODEL_OVERRIDE_FORBIDDEN`，用 `record_denied` 记一条拒绝 | `api/retrieval.py` |
| 命中测试里「在线纠偏」前端拼了一个假的 `ParagraphOut` | 新增 `GET /{kb_id}/documents/{document_id}/paragraphs/{paragraph_id}`（`view`），返回 `ParagraphOut` | `api/paragraphs.py`、`paragraphs_service.py` |
| `retrieval/service.py` 505 行，已超限 | 已在提交 v2 前完成一半：`_pick_paragraphs`、`_paragraph` 移到新文件 `retrieval/assemble.py`，改名为 `pick_paragraphs`、`build_paragraph`，现在 454 行。`_vector_trace`、`_make_trace` 依赖服务内部的 `_Embedded`、`_Ranked`，移到 `trace.py` 会循环导入；K-B1 加执行详情字段前，如果还要再拆，就连同这两个内部类一起移到 `retrieval/trace_build.py` | — |
| `sources_service.py` 正好 500 行 | 拆成 `sources_common.py`（`_find_duplicate`、`_insert_doc_unique`、`_ensure_md_filename`、`kb_ref_from`、`_doc_uuid`）、`sources_faq.py`、`sources_web.py`；改 `api/sources.py` 的导入 | — |
| `bases_service.py`、`documents_service.py` 各 494 行，第二步还要加功能 | `RowPage`、`invalid_cursor`、`time_cursor`、`parse_time_cursor`、`name_filter`、`newest_first_page` 移到新文件 `paging.py`；`dispatch`、`dispatch_each` 移到 `dispatch.py`；`documents_service.py` 的 `list_paragraphs` 和两个位置游标函数移到 `paragraphs_query.py`。调用方改成从新位置导入，不在旧文件留转发 | — |

拆文件的约束：

- 知识库在 `code_shape_baseline.json` 里没有条目，搬过去的函数本来就合规；搬的时候不改函数体，不引入新违规。
- 只搬不改行为：拆完跑被搬函数的原有测试，不新增测试。

### 1.2 前端（K-F1）

| 问题 | 改法 |
| --- | --- |
| 逆向诊断补同义词：后端不生效、前端照样提示「已保存」 | 依赖 1.1 第一条：响应为空提示「没有变化」，非空提示「已保存」 |
| 绑定问法前端允许 500 字（`QUERY_MAX_LENGTH`），后端上限 300 | `api/knowledgeParagraphs.ts` 导出 `PARAGRAPH_QUESTION_MAX_LENGTH = 300`，`BindQuestionDialog`、`ParagraphQuestionsDialog` 都用它 |
| v2 弹窗没设长度上限 | `ParagraphEditDialog`（正文 `MAX_PARAGRAPH_CHARS`、标题层级）、`FaqImportDialog`（问题 300、答案 `MAX_PARAGRAPH_CHARS`、分类 120、相似问法 15 条）、`ParagraphQuestionsDialog`、`TermSynonymsDialog`（每个 64 字、最多 16 个）按后端 schema 设 `maxlength` 和条数上限。常量放在对应的 `src/api/knowledge*.ts`，和后端同名 |
| 段落启停后知识库读数不刷新 | `ParagraphList.vue` 的 `toggleEnabled` 成功后 `emit('changed')` |
| 命中测试里在线纠偏用的是拼出来的段落，保存后不刷新 | 打开前用 1.1 的新接口取真实段落；保存后 `emit('changed')` 并重跑命中测试 |
| `ReverseDiagnosisPanel.vue` 413 行 | 按 v2 设计拆成 `ReverseDiagnosisBar.vue`（五级漏斗）和 `CandidateInspector.vue`（候选透视、调阈值、绑问法、补同义词、在线改段），`ReverseDiagnosisPanel.vue` 只做组合，或直接删掉、由 `HitTestTab` 组合两者 |
| `HitTestTab.vue` 290 行 | 动作处理（加入评测、记入待优化、绑问法、改段）抽到 `retrieval/useHitTestActions.ts` |
| `documentFormat.ts` 350 行 | 解析报告相关的格式化（图片统计、花费、告警参数 `WARNING_PARAMS`）移到 `documents/parseReportFormat.ts` |
| 只读用户能看到改写、重排模型的选择框 | `HitTestParams` 里两个模型选择只在 `kbAllows(kb, 'edit')` 时渲染 |
| 回流池删除借用了 `kbRetrieval.cases.deleteConfirm` | 加自己的键 `kbRetrieval.missed.deleteConfirm` |
| 定义了没用上的 i18n 键 `knowledge.baseStatus.active`、`kbDocuments.sourceType.file` | 先查有没有动态拼键用到；确实没用就删 |
| v2 组件没有测试 | 给 `MissedQueriesSection`、`EvalSynthesizeDialog`、`BindQuestionDialog`、`TermSynonymsDialog` 和拆出来的两个诊断组件补组件测试 |

界面规范偏差（`locales/kbRetrieval`、`locales/kbBases`）：

- `reverse.title`「逆向诊断漏斗（从结果倒查源头）」改成「逆向诊断」。
- `reverse.stage*` 去掉编号：「输出段落」「重排与阈值」「RRF 融合」「双路召回」「源分块」。
- `params.tags`「标签过滤（逗号分隔）」：输入框换成可新建条目的多选（`ElSelect multiple filterable allow-create`），占位「标签」；第二步改为从标签列表里选（第 5.5 节）。
- 设置里的「访问控制」开关紧跟一句后果提示，和外发、图片两项写法一致：「开启后，只有被授予使用权限的人和智能体能检索这个库」。

### 1.3 用量归属的填写（K-B1）

依赖 model-hub-v2.md 第 3 节给 `AttributionContext` 加的字段 `kb_id`、`document_id`、`purpose`。枚举 `UsagePurpose` 的取值以那份文档第 3.2 节为准。用途按业务场景分；同一场景里的查询向量、重排、改写，靠流水的 `category`（embedding、rerank、llm）区分，不另设用途。知识库侧：

- 把 `retrieval/models.py` 的 `knowledge_attribution(user_id)` 扩成 `knowledge_attribution(user_id, *, kb_id=None, document_id=None, purpose)`；
- 各处一律经它构造，不再直接 `AttributionContext(...)`。

| 调用点 | purpose | kb_id | document_id | user_id |
| --- | --- | --- | --- | --- |
| `ingest/embedding.py` 入库向量化 | `ingest_embed` | 文档所在库 | 文档 | 上传人（现状） |
| `ingest/ocr_stage.py` | `ocr` | ✓ | ✓ | 上传人 |
| `ingest/figure_stage.py` | `figure_describe` | ✓ | ✓ | 上传人 |
| `paragraph_chunks.py` 在线改段、补段、绑问法的向量化；FAQ 导入 | `ingest_embed` | ✓ | ✓ | 操作人 |
| `paragraph_questions.py` 生成问法 | `question_generate` | ✓ | ✓ | 操作人 |
| `retrieval/service.py`、`retrieval/rerank.py`、`retrieval/query_rewrite.py`：命中测试 | `hit_test` | 只检索一个库时填，多库为空 | — | 请求人 |
| 同上：运行时检索（还没有调用方） | `retrieval` | 同上 | — | 请求人 |
| `eval_runs.py`、`retrieval/evaluation.py`、`spaces/verify.py` 评测 | `eval_run` | ✓ | — | 提交人 |
| `eval_synthesize.py` | `eval_synthesize` | ✓ | — | 操作人 |
| `spaces/backfill.py` | `space_backfill` | ✓ | 有（按批次的文档） | 发起人 |

实现要点：

- 检索服务默认填 `hit_test`。`RetrievalRequest.attribution` 已经带了 purpose 时（评测传 `eval_run`），查询向量、重排、改写三步都沿用它，不覆盖。
- `tests/helpers/knowledge_fakes.py` 的 `FakeModelHub` 记录每次调用的 attribution，测试按调用点断言。

### 1.4 v2 收口时新发现的问题（K-B1、K-F1 一并修）

核对 knowledge-v2.md 时发现，2026-12-21。

| 问题 | 改法 | 归属 |
| --- | --- | --- |
| 同义词上限：前端 `terms/terms.ts` 的 `TERM_SYNONYMS_MAX = 20`，后端 `MAX_SYNONYMS_PER_TERM = 16` | 前端改成 16，注释指向 `TermUpdateIn` | K-F1 |
| 全角 `＝`：前端 `splitTerms` 当作赋值号，后端 `_parse_inline_entry` 只认半角、而且在规范化之前判断，「红冲＝费用冲销」会被存成一个术语 | 后端先把全角 `＝` 折成半角再拆；前后端各加一条用例 | K-B1（后端）、K-F1（用例） |
| 绑定关联问题全部已存在时返回 201 加空列表，两个弹窗仍提示成功；AI 生成的问题全部重复时也一样 | 前端按返回条数提示「已存在」；后端不改 | K-F1 |
| 打开改写开关、不选模型时什么都不发生：占位写「系统默认」，后端没有 `query_model_or_route` 就不改写 | 跟着第 2.1 节的 `knowledge_base.query_model_or_route`：库上设了就用库上的；都没有时开关不可打开，并在开关旁边就近提示 | K-B1 / K-F3（随第二步） |
| `ParagraphQuestionsGenerateIn.model_or_route` 在 schema 里可空，运行时为空却报 400 `MODEL_TARGET_REQUIRED` | 为空时先用库上的 `query_model_or_route`，还没有才报 400；schema 的描述写清 | K-B1 |
| 合成评测的候选池不排除过期文档；只取按文档创建时间倒序的前 300 段，大库里的旧文档抽不到 | 排除过期和停用的文档；先按文档分组，每个文档取若干段，再均匀抽样 | K-B1 |
| FAQ 导入生成的 Markdown 原文件没有分类标题，「重新解析」后标题路径里的分类会丢；按这份 Markdown 去重，只有分类不同的两次导入会被判为重复 | 原文件写上分类标题（`# 分类` / `## 问题`） | K-B1 |
| 查询改写：回包不是合法 JSON 时，`rewritten_queries` 记成了原问题；没有单独的超时 | 降级时 `rewritten_queries` 为空，执行详情另记降级原因（第 3.5 节）；改写单独设超时，常量放 `query_rewrite.py` | K-B1（超时）、K-B3（降级原因） |
| 测试缺口：FAQ、网页导入和刷新没有逐级守卫测试；`DocumentsV2.test.ts` 的「edits paragraphs online」实际只测了添加关联问题；`test_knowledge_eval_v2_and_missed_pg.py` 注释写了全半角和大小写，实际只测了首尾空白 | 补守卫测试；按名字补全用例，或改名 | K-B1、K-F1 |

并发换模型时，`_lock_with_embeddings`、`_commit_questions` 只补算一次缺的空间，第二次加锁前写集合又变了会报 KeyError。概率很低，这一轮只加一条日志和清楚的错误码，不改算法（K-B1）。

## 2 数据模型与迁移

迁移 `backend/migrations/versions/20261222_0009_knowledge_admin.py`：

- `revision = "20261222_0009"`、`down_revision = "20261222_0008"`（模型中心的用量归属迁移，以 model-hub-v2.md 为准）。
- 由第二步的主控骨架写，同时改 `tables.py`。

### 2.1 `knowledge_base`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `paragraph_count` | `int not null default 0` | 提供检索的段落数（文档未删除、在线版本、段落 `enabled`） |
| `question_count` | `int not null default 0` | 启用的关联问题分块数 |
| `storage_bytes` | `bigint not null default 0` | 未删除文档的 `size_bytes` 之和（原文件，不含 blocks.json、图片） |
| `processing_count` | `int not null default 0` | 状态为上传中、处理中的文档数 |
| `failed_count` | `int not null default 0` | 状态为失败的文档数 |
| `content_updated_at` | `timestamptz null` | 未删除文档 `updated_at` 的最大值：最近一次文档变动 |
| `query_model_or_route` | `varchar(128) null` | 查询改写模型；为空时改写不执行 |

- `chunk_count` 的口径改成只数 `source_type = BODY`。
- 上面这些统计都由 `counts.py` 的同一条 `UPDATE` 维护，仍然单独成事务、在文档级事务之后做；不改 `version`、`updated_at`。
- 迁移的数据步骤对所有 `status = 'active'` 的库执行一次这条统计。
- `retrieval_defaults` 是 JSONB，`RetrievalDefaults` 加 `rewrite_query: bool = False`，不需要迁移。

### 2.2 `kb_document`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `stage_timings` | `jsonb not null default '{}'` | 本次构建各阶段的时间：`{"parse": {"started_at": …, "finished_at": …, "ms": 1234, "runs": 1}, "ocr": …}` |
| `build_started_at` | `timestamptz null` | 本次构建开始（提交上传、重试、重新分块、重新解析时置为 now，同时清空 `stage_timings`） |
| `ready_at` | `timestamptz null` | 本次构建进入就绪的时间 |
| `removed_paragraph_shas` | `varchar(64)[] not null default '{}'` | 手工删除的源文件段落的哈希（第 4 节） |

阶段时间为什么单独一列、不放进 `parse_report`：

- `parse_report` 是内容报告，由解析、OCR 阶段整体写入；阶段时间由 `ingest/stages.py` 在认领和提交时写，是流水线的元数据。
- 两者分开写，不会在 OCR 合并写报告时互相覆盖。
- `runs` 是这一阶段在本次构建里被认领的次数，租约过期重跑时加 1。

### 2.3 `kb_paragraph`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `origin` | `varchar(8) not null default 'parsed'` | `parsed`（源文件）/ `edited`（手改过）/ `added`（手工新增）；CHECK `ck_kb_paragraph_origin` |
| `origin_sha` | `varchar(64) null` | `edited` 时为第一次手改之前的 `content_sha`；其余为空 |

迁移前已经在线改过的段落认不出来，按 `parsed` 处理；v2 尚未发布，可以接受。

### 2.4 `kb_space_migration`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `backfill_started_at` | `timestamptz null` | 进入回填的时间，用来算速率 |

### 2.5 IAM：按 id 批量查姓名（归属 K-B2，同步改 iam-v1.md 第 5.2 节）

- `GET /api/admin/v1/iam/directory/users?ids=…&ids=…`：
  - `ids` 为 1–100 个，去重；
  - 守卫只要求登录（`current_principal`），路由覆盖测试按「挂了守卫」计（待确认，见第 10 节第 1 条）。
- 响应 `list[UserNameOut{id, display_name, username, status}]`：
  - 含已停用的用户；
  - 不存在、已删除的不返回，前端退回显示 id；
  - 不返回邮箱。
- 存储端口加 `get_users_by_ids(ids) -> list[UserRecord]`：
  - 内存版和 SQL 版都实现，行为契约写进 `tests/helpers/iam_store_contract.py`；
  - SQL 版一条 `WHERE id = ANY(:ids)`。
- `user_service.py` 已 481 行，逻辑放新文件 `app/iam/directory_service.py`，接口加在 `app/iam/api/directory.py`。

## 3 接口变化

前缀 `/api/admin/v1/knowledge-bases`。读接口挂 `view`，写接口挂 `edit`；新增字段都给默认值，旧数据能读。

### 3.1 知识库

- `KnowledgeBaseOut` 加字段：
  - `paragraph_count`、`question_count`、`storage_bytes`、`processing_count`、`failed_count`、`content_updated_at`、`query_model_or_route`；
  - `last_eval: KbLastEvalOut | None`，取自已有的 `knowledge_base.last_eval`：`recall_at_5`、`mrr`、`vector_recall_at_5`、`case_count`、`evaluated_count`、`space_id`、`ran_at`。
- `KnowledgeBaseCreateIn`、`KnowledgeBaseUpdateIn`：
  - 加 `query_model_or_route`，校验同 `rerank_model_or_route`；
  - `retrieval_defaults` 多一个 `rewrite_query`。
- `GET /{kb_id}/usage?days=30&document_id=` → `KbUsageOut`（`view`）：
  - 字段沿用模型中心的 `UsageTotalsOut`（`calls`、`failed_calls`、`input_tokens`、`output_tokens`、`cost_cny` 等），再加 `since`、`until`、`by_purpose: list[KbUsagePurposeOut]`（每行多一个 `purpose`）；
  - `days` 取 1–90；
  - 转调 `ModelHubPort` 上的用量汇总方法，按 `kb_id`（可加 `document_id`）过滤、按 purpose 分组，方法名以 model-hub-v2.md 为准，由第二步主控骨架加进 `app/knowledge/ports.py`；
  - 用知识库的 `view` 守卫，不要求 `model.read`；
  - 0008 之前的流水没有 `kb_id`，统计从上线之后开始。

### 3.2 文档

- `DocumentOut` 加 `stage_timings: dict[str, StageTimingOut]`、`build_started_at`、`ready_at`、`attempts`。
- `DocumentDetailOut`：
  - 加 `question_count`、`edited_paragraph_count`、`added_paragraph_count`、`removed_paragraph_count`；
  - `chunk_count` 改为只数正文分块。
- `GET /{kb_id}/documents` 加查询参数：
  - `tags`：可重复，命中任一即可，走 GIN 索引；
  - `source_type`；
  - `expired`：`true` 只看已过期，`false` 只看未过期，不传不过滤。
- `GET /{kb_id}/document-tags` → `list[TagCountOut{tag, count}]`（`view`）：未删除文档的标签和文档数，按数量倒序，最多 200 个。
- `POST /{kb_id}/documents/batch`（`edit`）：
  - 请求 `DocumentBatchIn{document_ids: list[uuid] 1–100, action, tags?, expires_at?}`；
  - `action` 取 `enable`、`disable`、`delete`、`add_tags`、`remove_tags`、`set_expires`；
  - 响应 `DocumentBatchOut{succeeded: list[str], failed: list[DocumentBatchFailureOut{document_id, code}]}`。
  - 按集合写：
    - 按 id 排序后一次 `FOR UPDATE` 锁文档，锁顺序同单个文档的写（先共享锁知识库写集合，再排他锁文档）；
    - 启停一条 `UPDATE` 改文档和分块、向量的 `enabled`；
    - 删除置为删除中后用 `dispatch_each` 投递清理；
    - 提交后刷新一次统计。
  - 单个文档状态不允许（如处理中不能启停）记进 `failed`，不让整批失败。
  - 审计记一条 `knowledge.document.batch`，summary 为 `{action, count, failed}`，不逐条记。
- `GET /{kb_id}/documents/{document_id}/download` → `DownloadLinkOut{url, expires_at, filename}`（`view`）：
  - 用对象存储的 `presign_get_url`，按浏览器可达的地址生成，`Content-Disposition` 带原文件名；
  - 上传中、删除中返回 409 `DOCUMENT_STATE_CONFLICT`；
  - 下载原文件是数据外带，记审计 `knowledge.document.download`。

### 3.3 段落与分块

- `ParagraphOut` 加 `origin`。
- `GET /{kb_id}/documents/{document_id}/paragraphs/{paragraph_id}`（`view`，第一步加）。
- `GET /{kb_id}/documents/{document_id}/chunks?paragraph_id=&cursor=&limit=` → `CursorPage[ChunkOut{id, paragraph_id, position, source_type, content, enabled}]`（`view`）：只列在线版本。
- 在线改段、补段、删段按第 4 节维护 `origin`、`origin_sha`、`removed_paragraph_shas`。

### 3.4 术语

- `GET /{kb_id}/terms` 加 `q`：按 `fold` 匹配主词或任一同义词。
- `POST /{kb_id}/terms` 的合并语义见第 1.1 节。

### 3.5 命中测试

- `HitOut` 加 `token_count`：命中段落的 token 数，前端不再写死 0。
- `TraceCandidateOut` 加三个字段：
  - `route_scores: dict[str, float]`：各路原始分，向量路是余弦距离，关键词路是 `ts_rank_cd`，取自 `RouteHit.score`；
  - `token_count`；
  - `outcome`，取值如下：

| outcome | 含义 |
| --- | --- |
| `returned` | 进入结果 |
| `merged` | 同一段落已有排名更靠前的分块入选 |
| `not_reranked` | 开了重排，但融合名次在重排候选数之外 |
| `below_threshold` | 重排分低于阈值 |
| `top_n_cut` | 段落去重后排在 top_n 之外 |
| `budget_cut` | 超出 token 预算 |

- `RetrievalTraceOut` 加：
  - `rewrite: TraceRewriteOut | None{model_or_route, resolved_model, ms, degraded, error}`，`degraded` 取 `no_model`、`timeout`、`error`；
  - `neighbor_ms`；
  - `budget: TraceBudgetOut{limit, used}`。
- 距离过滤在 SQL 里做，被过滤的不进候选；`trace.options` 里的 `max_vector_distance` 已能说明当时的阈值，不另加字段。
- `CandidatePreviewOut` 去掉 `paragraph_content`（决策 5）。
- 403 规则见决策 2。

### 3.6 评测

- `EvalCaseOut` 加 `expected_paragraphs: list[ExpectedParagraphOut{id, document_id, document_name, title_path, snippet}]`：一次批量查询，失效的段落不在里面，仍在 `stale_paragraph_ids`。
- `EvalRunBriefOut` 加 `options: RetrievalOptions | None`，列表上能看出哪次带了自定义参数。
- 逐条结果（倒数排名、首次命中名次、向量路召回、检索到的段落）已在 `CaseResultOut`，只是页面没显示。

### 3.7 换模型

- `MigrationOut` 加：
  - `backfill_started_at`；
  - `rate_per_minute: float | None`：已完成块数 ÷ 回填开始以来的分钟数，只在回填中给；
  - `eta_seconds: int | None`：（总块数 − 已完成）÷ 速率；
  - `cost_cny: float | None`：转调用量汇总，`kb_id` + `space_backfill`，时间从 `created_at` 到 `finished_at` 或现在。
- 列表接口的花费按迁移批量查一次用量，不逐条查。

### 3.8 错误码与审计

| 错误码 | 状态 | 场景 |
| --- | --- | --- |
| `HIT_TEST_MODEL_OVERRIDE_FORBIDDEN` | 403 | 只有 `view` 却自选了改写或重排模型 |
| `DOCUMENT_STATE_CONFLICT` | 409 | 沿用：下载时文档在上传中、删除中；批量操作里单个文档的失败码 |
| `DOCUMENT_NOT_FOUND` | — | 沿用：批量操作里单个文档的失败码 |

新增审计动作：`knowledge.document.batch`、`knowledge.document.download`。前端 `components/audit/catalog.ts` 同步加文案，由 K-F2 负责。

## 4 手工修改的继承

段落写入时维护：

| 操作 | `origin` | `origin_sha` | `removed_paragraph_shas` |
| --- | --- | --- | --- |
| 改正文（`parsed` 的段落） | 改成 `edited` | 记改之前的 `content_sha` | — |
| 再改（已是 `edited`） | 不变 | 不变（始终是源文件的哈希） | — |
| 改 `added` 的段落 | 不变 | — | — |
| 只改启停 | 不变 | 不变 | —（启停沿用已有的按 `content_sha` 继承） |
| 补段 | `added` | 空 | — |
| 删 `parsed` 或 `edited` 的段落 | — | — | 追加它的源文件哈希（`origin_sha` 或 `content_sha`） |
| 删 `added` 的段落 | — | — | — |

重建时，在 chunk 阶段、`build_version_rows` 之前，新文件 `ingest/manual_edits.py` 读当前在线版本的手改、新增和删除，然后逐条处理新解析出的段落草稿：

1. 草稿的哈希在 `removed_paragraph_shas` 里：跳过，计「保持删除」。
2. 草稿的哈希等于某个 `edited` 段落的 `origin_sha`：换成手改后的标题路径和正文，新版本里仍为 `edited`、`origin_sha` 不变，计「保留手改」。
3. 其余照常。

全部草稿处理完后：

- 把 `added` 段落按原来的相对顺序接在最后；启停和关联问题照旧按 `content_sha` 继承。
- 没匹配上的 `edited` 段落和删除记录都算「被源文件覆盖」：
  - 新版本的 `removed_paragraph_shas` 只留匹配上的；
  - 被覆盖的删除不再保持，这一段按源文件内容恢复。
- 写回 `parse_report.manual = {"kept_edited": n, "kept_added": n, "kept_removed": n, "overridden": n}`；`overridden > 0` 时在 `warnings` 加 `manual_overridden:<n>`。
  - chunk 阶段原来不写 `parse_report`，这一步在新文件 `ingest/report_update.py` 里写一个按键合并的小函数 `merge_parse_report(session, document_id, patch)`；
  - 第三步 K-Q 写 `cleaning` 统计时复用这个函数。
- 改了分块策略（如 `paragraph_max_chars`）会让段落重新切，手改多半匹配不上：确认框里写明「手工修改过的 n 段，源文件里对应内容变了的会被覆盖」。

## 5 页面变化

都遵守界面规范：

- 读数只写指标名和数值；
- 筛选不加字段标签，占位文字写字段名；
- 计数只出现在分页条；
- 风险提示放进确认框；
- 不写操作说明。

### 5.1 知识库列表与页头（K-F2）

- **列表** `KbTable`：
  - 列为名称、文档、分块、存储、向量空间、状态、更新时间；
  - 向量空间单元格：第一行空间名，第二行小字写模型名和维度（经 `useModelCatalog`，没有 `model.read` 时只显示空间名）；
  - 状态列：在已有的「删除中」「换模型中」之外，`failed_count > 0` 时加红色标签「失败 n」，`processing_count > 0` 时加「处理中 n」；
  - 更新时间取 `content_updated_at`，为空时退回 `updated_at`。
- **页头** `KbHeader`：
  - 读数为文档、段落、分块、关联问题、存储、Recall@5、MRR、近 30 天花费；
  - 没评测过时不出现 Recall@5、MRR 两项；
  - 花费读数悬停或点开，按用途列出花费和调用次数（构成，算新信息）；用途名走 i18n，键与 purpose 值一致；
  - 有失败、处理中的文档时，读数旁出现「失败 n」「处理中 n」，点击切到文档页签并带上状态筛选；
  - 读数做成独立组件 `bases/KbReadouts.vue`。

### 5.2 文档（K-F2）

- **筛选**：状态、标签（多选，选项来自 `/document-tags`）、来源、有效期（「未过期」「已过期」）、名称搜索。
- **批量**：
  - 表格加勾选列，选中后工具栏换成批量操作：启用、停用、加标签、移除标签、设有效期、删除；
  - 删除的确认框写数量和后果（不可恢复）；
  - 结果按 `failed` 提示「n 个未处理」，悬停列出原因。
- **行操作**：加「下载」。
- **详情抽屉**：
  - 读数：段落、分块、关联问题、处理耗时（`ready_at − build_started_at`）；
  - 阶段耗时：按阶段列出「解析 12.3 秒」，重跑过的阶段加「×2」；
  - 解析摘要：补解析器、整份 OCR、分析器版本（取 `parse_report`）；
  - 重试次数：`attempts > 0` 时显示在状态旁；
  - 花费：OCR、图片识别两项沿用；向量化、生成问法等取 `/usage?document_id=`，按用途列出；
  - 上传人显示姓名（`useUserNames`）；
  - 下载按钮。
  - 详情抽屉的新读数放进新组件 `documents/DocumentReadouts.vue`，`DocumentDrawer.vue` 不再变长。
- **段落列表**：
  - 每段显示 token 数；
  - 手改的段落标「已修改」，手工新增的标「手工添加」；
  - 每段可展开「分块」，按需请求 `/chunks?paragraph_id=`，列出分块正文和类别（「正文」「关联问题」）。
- **确认框**：重新分块、重新解析的确认框写出手改后果。`edited_paragraph_count + removed_paragraph_count > 0` 时写「手工修改过的 n 段，源文件里对应内容变了的会被覆盖」；重新解析还沿用现有的 OCR、视觉模型费用提示。
- **FAQ 导入**：
  - 弹窗分两种来源：粘贴表格、CSV 文件；
  - 两种都解析成预览表（问题、答案、相似问法、分类），可以逐行改、删，提交前按 500 条上限截断并提示；
  - 粘贴解析拆到 `documents/faqTable.ts`（纯函数，单测覆盖）。

### 5.3 术语（K-F2）

- 加搜索框（占位「术语」），走 `q`。
- 创建人显示姓名。

### 5.4 设置（K-F2）

- 「检索」区块加两项：
  - 查询改写开关（`retrieval_defaults.rewrite_query`）；
  - 改写模型（`ModelTargetSelect`，只列对话模型）。
  - 开关打开、模型为空时提交前拦下。
- 「全部重新解析」与「全部重建」分开，任何时候都显示：
  - 调 `POST /{kb_id}/reindex` 并带 `reparse=true`；
  - 确认框写两类后果：会再次调用 OCR、视觉模型并产生费用；手改的段落源文件里变了的会被覆盖。
- 删除中的知识库，授权页签只读：`components/grant/ResourceGrantPanel.vue` 加 `readonly` 属性，增删改按钮不渲染。

### 5.5 命中测试与逆向诊断（K-F3）

- **参数**：
  - 标签过滤改成从 `/document-tags` 选；
  - 改写开关在库上配了改写模型或本人有 `edit` 时可用；
  - 两个模型选择只给有 `edit` 的人（第一步已做）。
- **执行详情** `TraceDetail`：
  - 实际生效的参数（`trace.options`，只列和库默认不同的项）；
  - 改写：模型、耗时、降级原因；
  - 邻段补全耗时；
  - token 预算「已用 1820 / 3000」。
- **命中卡片**：显示 token 数。段落比一个分块长、命中的只是其中一块时（`HitOut.matched_chunks` 里第一个在正文里找得到、又不是整段的），收起只显示这一块，前后还有字时加省略号；展开看全文，这一块浅色高亮。表格分块带表头、在正文里找不到，照旧从头显示（2026-12-22）。
- **诊断漏斗** `ReverseDiagnosisBar`：每一级显示留下和淘汰的数量，按 `outcome` 归类。
- **候选透视** `CandidateInspector`：
  - 每条候选显示各路原始分、名次、融合分、重排分和淘汰原因（`outcome` 的 i18n 短句，如「低于阈值」「超出预算」）；
  - 展开时按段落 id 取全文；
  - 原地动作沿用第一步。

### 5.6 评测（K-F3）

- **读数**：Recall@5、MRR、向量路 Recall@5，副标题写「较上次 +0.03」（有上一次成功作业时）。
- **趋势**：Recall@5 和 MRR 两条线，有图例，横轴是作业时间，用共享组件 `components/common/TrendChart.vue`。
- **作业表**：
  - 加向量路 Recall@5、空间、耗时（`finished_at − started_at`）；
  - 带自定义参数的作业加标签「自定义参数」，悬停列出参数。
- **作业抽屉**：逐条结果显示倒数排名、首次命中名次、向量路召回；失效用例标出来。
- **用例列表**：期望段落显示「文档名 · 标题路径」和摘要，不显示 id。
- **运行评测**：可以带参数，弹出复用 `HitTestParams` 的参数面板，提交 `options`。
- **回流池**：加来源列（「命中测试」「运行时」）和首次出现时间。
- **姓名**：提交人、创建人显示姓名。

### 5.7 换模型（K-F3）

- **进度**：进度条旁写「已完成 1200 / 5000」，回填中再加「每分钟 300 块」「预计剩余约 13 分钟」，以及花费「¥0.42」。
- **详情**：自动切换、发起人、切换人和切换时间、完成时间；人名显示姓名。
- **评测对比** `MigrationEval`：加向量路 Recall@5 和评测用例数。
- 前端封装了但没用上的 `getMigration`：选中一行时用它取最新详情，否则删掉。

## 6 检索质量能量化（K-Q）

- **样本库**（knowledge-figures-v1.md 第 8.3 节，F6）：
  - `backend/tests/corpus/knowledge/`：生成合成文档的代码，以及每个样本的 `expect.yaml`；
  - 录下来的 OCR、视觉模型回包存成 JSON；
  - `tests/unit/test_knowledge_corpus.py` 逐个样本检查「必须出现」「不能出现」、段落数范围、标题路径；
  - 三条分块规则（短段合并、标题去重、水印）各有样本覆盖。
- **私有样本**：`backend/.local-corpus/`（DOC-0 已加进 `.gitignore`；没加就由 K-Q 补）。
- **对比报告**：`backend/scripts/knowledge_corpus_report.py` 对每份文档输出段落数、检索块数、噪音占比、图片统计，并和上次结果对比。
- **清洗统计**：
  - `ingest/cleaning.py` 返回统计 `{chars_in, chars_removed, page_edges, watermarks}`；
  - chunk 阶段用 `merge_parse_report` 写进 `parse_report.cleaning`；
  - 去掉的字符超过 30% 时加告警 `noise_high:<百分比>`；
  - 前端 `parseReportFormat.ts` 的告警参数、文案补上这一条，文档详情的解析摘要加「清洗去除 n 字」。
- **基线评测**：
  - `backend/cli.py` 加子命令 `kb-eval-matrix --kb <id>`，按固定组合各跑一次评测：
    - 默认参数；
    - 关重排；
    - 邻段窗口 1；
    - 开改写，用库上的改写模型；
  - 打印 Recall@5、MRR、向量路 Recall@5 的对比表；
  - 同义词的增益用「补同义词前后各跑一次」得出，由人操作；
  - 样例库由用户提供真实文档；跑出的数字记进本文档第 11 节；
  - 会调用外部模型、产生费用，跑之前要用户同意。
- **百度图表解析**：用真实统计图试一次 `analysis_chart`，要用户提供图片并同意费用；结果记进 knowledge-figures-v1.md 第 11 节第 4 条。

## 7 代码放哪

后端新文件：

| 文件 | 内容 |
| --- | --- |
| `retrieval/assemble.py` | 从 `service.py` 移出的段落挑选与组装（K-B1）；第二步加淘汰原因的判定（K-B3） |
| `sources_common.py`、`sources_faq.py`、`sources_web.py` | 从 `sources_service.py` 拆出（K-B1）；`sources_service.py` 删除 |
| `paging.py`、`dispatch.py`、`paragraphs_query.py` | 从 `bases_service.py`、`documents_service.py` 移出（K-B1） |
| `stats_service.py`、`schemas/stats.py`、`api/stats.py` | 知识库用量 `/usage`、标签统计 `/document-tags`（K-B2） |
| `documents_query.py` | 文档列表的筛选（K-B2） |
| `documents_batch.py` | 批量操作（K-B2） |
| `documents_files.py` | 下载链接、分块列表（K-B2） |
| `ingest/manual_edits.py`、`ingest/report_update.py` | 第 4 节（K-B2） |
| `spaces/progress.py` | 速率、预计剩余、花费（K-B3） |
| `app/iam/directory_service.py` | 批量查名（K-B2） |

- 统计列的维护仍在 `counts.py`，阶段时间写在 `ingest/stages.py`，`ready_at` 写在 `ingest/finalize.py`。
- 第二步之后，下列文件只减不加：`retrieval/service.py`、`bases_service.py`、`documents_service.py`、`chunk_stage.py`（459 行，只加一处调用）、`ocr_stage.py`（465 行，不动）。

前端新文件：

| 文件 | 内容 |
| --- | --- |
| `retrieval/ReverseDiagnosisBar.vue`、`retrieval/CandidateInspector.vue`、`retrieval/useHitTestActions.ts` | 第一步（K-F1） |
| `documents/parseReportFormat.ts` | 第一步从 `documentFormat.ts` 移出（K-F1） |
| `bases/KbReadouts.vue`、`bases/KbUsagePopover.vue` | K-F2 |
| `documents/DocumentReadouts.vue`、`documents/StageTimings.vue`、`documents/DocumentBatchBar.vue`、`documents/ChunkList.vue`、`documents/faqTable.ts`、`documents/FaqPasteImport.vue` | K-F2 |
| `eval/EvalTrend.vue`、`eval/EvalRunParams.vue` | K-F3 |
| `spaces/MigrationProgress.vue` | K-F3 |

主控骨架提供（第 8.4 节）：`src/api/` 下的封装、`composables/useUserNames.ts`；`components/common/TrendChart.vue` 来自模型中心的 MH-F2。

## 8 分工与顺序

所有代理遵守 AGENTS.md 和 knowledge-v1.md 第 16 节的工程约束：

- 只跑自己改动相关的测试和检查；
- mypy 用独立缓存目录；
- 不跑 `make gen-api`（只由主控跑），不做 git 操作；
- 汇报时列出跑过的测试文件、每项检查各跑几次。

### 8.1 第一步：K-B1、K-F1 并行

| 代理 | 文件 |
| --- | --- |
| K-B1 | `terms_service.py`；`retrieval/service.py`、`retrieval/trace.py`、`retrieval/assemble.py`、`retrieval/models.py`、`retrieval/rerank.py`、`retrieval/query_rewrite.py`；`sources_*.py`、`api/sources.py`；`bases_service.py`、`documents_service.py`、`paging.py`、`dispatch.py`、`paragraphs_query.py` 以及因搬家要改导入的调用方；`api/retrieval.py`、`api/paragraphs.py`、`paragraphs_service.py`；第 1.3 节表里的各调用点；`tests/helpers/knowledge_fakes.py`；相关测试 |
| K-F1 | `frontend/apps/admin/src/views/knowledge/**`；`locales/kbBases`、`kbDocuments`、`kbRetrieval`、`kbSpaces`、`knowledge`；对应测试 |

依赖：

- K-B1 的 1.3 节依赖模型中心骨架先加好 `AttributionContext` 的新字段（model-hub-v2.md）。骨架没到时，K-B1 先做 1.1 节，1.3 节放到最后。
- K-F1 用到的单段落接口，由主控在第一步开始前加好接口占位，跑 `make gen-api`，再在 `api/knowledgeParagraphs.ts` 封装 `getParagraph`。K-B1 写实现。

### 8.2 第二步：K-B2、K-B3、K-F2、K-F3 并行（第一步合并之后）

| 代理 | 文件 |
| --- | --- |
| K-B2 | `bases_service.py`、`counts.py`、`documents_service.py`、`documents_query.py`、`documents_batch.py`、`documents_files.py`、`stats_service.py`、`paragraphs_service.py`、`paragraphs_query.py`、`terms_service.py`、`ingest/manual_edits.py`、`ingest/report_update.py`、`ingest/chunk_stage.py`（只加调用）、`ingest/stages.py`、`ingest/finalize.py`；`api/bases.py`、`api/documents.py`、`api/paragraphs.py`、`api/terms.py`、`api/stats.py`；`schemas/bases.py`、`schemas/documents.py`、`schemas/paragraphs.py`、`schemas/terms.py`、`schemas/stats.py`；IAM：`app/iam/api/directory.py`、`app/iam/directory_service.py`、`app/iam/schemas/directory.py`、IAM 存储端口与两套实现、`tests/helpers/iam_store_contract.py`、`docs/design/iam-v1.md` |
| K-B3 | `retrieval/**`（含 `scope.py` 读库上的改写模型）、`api/retrieval.py`、`schemas/retrieval.py`、`schemas/common.py`；`eval_service.py`、`eval_runs.py`、`api/eval.py`、`schemas/eval.py`；`spaces/service.py`、`spaces/backfill.py`、`spaces/progress.py`、`api/spaces.py`、`schemas/spaces.py` |
| K-F2 | `views/knowledge/bases/**`、`documents/**`、`terms/**`、`settings/**`、`KnowledgeListView.vue`、`KnowledgeDetailView.vue`、`tabs.ts`；`components/grant/ResourceGrantPanel.vue`；`components/audit/catalog.ts`；`locales/kbBases`、`kbDocuments`、`knowledge`、`audit` |
| K-F3 | `views/knowledge/retrieval/**`、`eval/**`、`spaces/**`；`locales/kbRetrieval`、`kbSpaces` |

依赖：

- 迁移、`tables.py`、全部新增和改动的 schema 字段、新接口的占位、`ports.py` 的用量方法都在骨架里，四个代理拿到骨架才开工。
- K-B2、K-B3 都用 `FakeModelHub` 的用量汇总替身，替身由骨架加进 `knowledge_fakes.py`。
- K-B2、K-B3 互不改对方的文件；`schemas/common.py` 的 `RetrievalDefaults.rewrite_query` 由骨架加，K-B2 的设置校验只读它。

### 8.3 第三步：K-Q（第二步合并之后）

文件：`backend/tests/corpus/knowledge/**`、`tests/unit/test_knowledge_corpus.py`、`backend/scripts/knowledge_corpus_report.py`、`ingest/cleaning.py`、`ingest/chunk_stage.py`（只加清洗统计的写入）、`backend/cli.py`（`kb-eval-matrix`）、前端 `documents/parseReportFormat.ts` 与 `locales/kbDocuments`（`noise_high` 文案）、本文档第 11 节。

### 8.4 主控骨架

第一步之前：

- 单段落 `GET` 的路由占位和 `ParagraphOut` 响应；
- `make gen-api`；
- `api/knowledgeParagraphs.ts` 的 `getParagraph` 和 `PARAGRAPH_QUESTION_MAX_LENGTH`。

第二步之前：

- 迁移 `20261222_0009` 和 `tables.py`；
- 第 3 节全部新字段，带默认值，响应先按旧逻辑填 0 或空；
- 新接口的路由占位，返回空结果或 501；
- `ports.py` 的用量方法和 `FakeModelHub` 替身；
- `make gen-api`；
- 前端：
  - `src/api/knowledge*.ts`、`src/api/directory.ts` 的新封装；
  - `composables/useUserNames.ts`：批量、去重、缓存，查不到时退回 id；
  - `components/common/TrendChart.vue`：不由这里的骨架写，归模型中心的 MH-F2（model-hub-v2.md 第 11 节第 2 条），支持单序列柱状和多序列折线加图例。K-F3 开工前它应已合并。

每步合并后，主控跑一次这一侧的全量检查（用户说了再跑），并更新本文档的实现记录。

## 9 验收

| 条目 | 测试 |
| --- | --- |
| 给已有术语补同义词会合并并重算词位；全部重复时返回空 | `tests/integration/test_knowledge_terms_api_pg.py` 加用例；前端 `CandidateInspector` 组件测试断言两种提示 |
| 只有 `view` 的人自选模型被 403，有 `edit` 的可以；不带模型时 `view` 能用库上的改写模型 | `tests/security/test_knowledge_retrieval_guards.py`；`tests/integration/test_knowledge_retrieval_v2_pg.py` |
| 各调用点的归属：purpose、kb_id、document_id 符合第 1.3 节的表 | 新 `tests/unit/test_knowledge_attribution.py`（直接调各入口，断言 `FakeModelHub` 记下的 attribution）；入库、评测各用一个现有集成测试补断言 |
| 拆文件后行为不变，超限文件回到上限以内 | 被搬函数的原有测试全部通过；代码形状钩子不报新违规 |
| 手改的继承：重新分块后保留手改；源文件变了被覆盖并计数、出告警；新增段落保留在末尾；删除在源文件不变时保持 | 新 `tests/unit/test_knowledge_manual_edits.py`（纯函数）；新 `tests/integration/test_knowledge_manual_edits_pg.py`（改段 → 重新分块；换源文件 → 重新解析） |
| 库级统计：段落、关联问题、存储、处理中、失败、最近变动在上传、启停、删除、失败后正确；`chunk_count` 只数正文分块 | 新 `tests/integration/test_knowledge_stats_pg.py` |
| 阶段时间与处理耗时：一次完整入库后 `stage_timings` 有各阶段，`ready_at` 晚于 `build_started_at`；重试会清空重记 | 现有入库流水线集成测试补断言 |
| 文档筛选（标签、来源、过期）、标签统计、批量操作（部分失败不影响其他）、下载链接、分块列表 | 新 `tests/integration/test_knowledge_documents_admin_pg.py` |
| 权限：批量要 `edit`；下载、分块、标签、用量要 `view`；只有 `knowledge.manage_any` 的人都做不了；路由覆盖测试通过 | `tests/security/test_knowledge_bases_guards.py`、新 `tests/security/test_knowledge_documents_admin_guards.py`、`tests/security/test_iam_route_coverage.py` |
| 批量查名：两套 IAM 存储行为一致；不返回邮箱；超过 100 个被拒 | `tests/helpers/iam_store_contract.py` 加契约；新 `tests/security/test_iam_directory_users.py` |
| 知识库用量：按用途分组、按文档过滤，替身返回的数字原样到达 | `test_knowledge_stats_pg.py` 里用 `FakeModelHub` 的用量替身 |
| 执行详情：各路原始分、token 数、预算用量、改写降级原因；六种淘汰原因各有用例 | 新 `tests/unit/test_knowledge_trace_outcomes.py`；`test_knowledge_retrieval_v2_pg.py` 补断言 |
| 评测用例带期望段落内容；作业列表带 options | `tests/integration/test_knowledge_eval_v2_and_missed_pg.py` 补用例 |
| 换模型的速率、预计剩余、花费 | 新 `tests/unit/test_knowledge_migration_progress.py`；换模型集成测试补花费断言 |
| 迁移 0009 能升级、降级，ORM 与迁移一致 | `tests/integration/test_knowledge_migration_pg.py` |
| 前端各页签：权限分支（有、无 `edit` 时按钮和模型选择出不出现）、主流程、错误码文案、表格列（`probeTableColumns`）；中英文 i18n 键一致 | 各组件的 `*.test.ts`；`plugins/i18n.test.ts` |
| K-Q：每个样本满足 `expect.yaml`；清洗统计与 `noise_high` 告警 | `tests/unit/test_knowledge_corpus.py`、`tests/unit/test_knowledge_cleaning.py` |

## 10 待定与已定

1. **批量查名的权限**（已定，2026-12-21）：只要求登录，只返回姓名和用户名，不返回邮箱。
2. **手工删除的继承**（已定）：同手改。源文件里这一段没变就保持删除，变了就按新内容恢复，并计入「被源文件覆盖」。
3. **FAQ 导入**（已定）：这一轮只支持粘贴和 CSV，不支持 xlsx。
4. **用途枚举的名字**（已定）：用 model-hub-v2.md 第 3.2 节的取值，第 1.3 节已改。
5. **评测作业的保留条数**（推后）：仍是 20 条。要看更长的趋势，以后另建一张只记指标的历史表，不调大保留条数。
6. **全角标点**（已定，2026-12-22）：维持 knowledge-v1 的规则，正文入库前做 NFKC，全角标点改成半角，管理后台显示的也是半角。不另存原文。
7. **真实文档评测与图表解析实测**（推后）：`kb-eval-matrix` 基线和百度 analysis_chart 实测会产生费用，暂不跑，第 11 节先空着。

## 11 基线数字

由 K-Q 跑完后填写：样例库的说明、评测用例数，以及各组合的 Recall@5、MRR、向量路 Recall@5。

## 12 实现记录

### 12.1 第一步前端（K-F1）

- **拆分**：`ReverseDiagnosisPanel.vue` 只做组合（94 行），漏斗在 `ReverseDiagnosisBar.vue`，候选透视、调阈值、补同义词在 `CandidateInspector.vue`。标题行上的「存为库默认参数、反向绑定问法、记入待优化」三个按钮仍在 Panel 上，布局不变。`HitTestTab.vue` 的动作抽到 `useHitTestActions.ts`，分四个小 composable。`documentFormat.ts` 拆出 `parseReportFormat.ts`（图片统计、花费、告警文案）。
- **长度上限**：常量放在 `views/knowledge/limits.ts`，名字和后端一致（设计写的是 `src/api/knowledge*.ts`，K-F1 不改 api，先放这里，以后挪时只改导入）。
- **条目输入**：新共享组件 `TagListInput.vue`（原在 `views/knowledge/`，M2.1 挪到 `components/common/`），条目可删，回车或失焦添加，单条长度和条数都有上限，按 NFKC、不分大小写去重。用在 FAQ 标签与相似问法、网页导入标签、段落标题路径、同义词、命中测试的标签过滤。相似问法不再按逗号拆。
- **第二步要接着做的**：
  - K-F3：命中测试的标签过滤现在用 `TagListInput`；改成从 `/document-tags` 里选时，换成 `ElSelect`（设计写的是 `allow-create`；`ElSelect` 限不了单个标签的长度，没有选项时会弹出空下拉）。
  - K-F2：`kbDocuments.sourceType.file` 已删（没有引用）；按来源筛选时把「文件」的文案加回来。

### 12.2 第一步后端（K-B1）

- **拆文件**：`bases_service.py` 拆出 `paging.py`、`dispatch.py`；`documents_service.py` 拆出 `paragraphs_query.py`；`sources_service.py` 删掉，拆成 `sources_common.py`、`sources_faq.py`、`sources_web.py`（跨模块用的函数去掉了下划线）。`retrieval/service.py` 456 行，没再拆。
- **术语合并**：同义词并进已有主词后超过 16 个时，整批 400 `TERM_INVALID`，新词也不加；审计在有合并时多一个 `merged` 键。
- **命中测试自选模型**：403 `HIT_TEST_MODEL_OVERRIDE_FORBIDDEN`，拒绝审计的 summary 带 `fields`。接口参数超过 8 个，request、audit、principal 合成依赖 `CallerDep`。
- **用量归属**：`knowledge_attribution(user_id, *, kb_id, document_id, purpose, residency=OVERSEAS)`，知识库里只剩这一处构造 `AttributionContext`。检索三步共用 `retrieval_attribution`：没标用途时记 `hit_test`，只检索一个库时补 `kb_id`。回填只在一批分块都来自同一文档时填 `document_id`。换模型校验的评测记在发起人名下（`EvalTarget.requested_by`）。
- **改写模型存在哪**：现在读 `retrieval_defaults->>'query_model_or_route'`，但 `RetrievalDefaults` 没有这个字段，接口写不进去。第二步迁移 0009 加 `knowledge_base.query_model_or_route` 列时，同时改 `paragraph_questions._kb_query_model` 和 `model_refs._base_refs` 两处；「只读用户用库上的改写模型」（第 9 节验收第 2 条）也在那时做。
- **并发换模型**：写库前发现缺空间时记日志并报 409 `WRITE_SET_CHANGED`，不再抛 KeyError；前端文案在 `locales/knowledge`。
- **`model_refs`**：删除中的库也算引用（向量要等清理完才离开空间）。配置引用按需读 `get_settings()`，读不到时只记警告、跳过，不让删除失败。
- **其他**：`create_paragraph` 先查文档再向量化，文档 id 不对时不白调模型。改写超时 `REWRITE_TIMEOUT_SECONDS = 8.0`。

### 12.3 第二步骨架（主控，2026-12-22）

**已经是真实数据的**（第二步不用再做）：

- 迁移 `20261222_0009`：第 2 节的全部列、`ck_kb_paragraph_origin`，以及两步数据迁移：
  - 改写模型从 `retrieval_defaults` 的键搬到 `knowledge_base.query_model_or_route`；
  - 按新口径重算一次库级统计。
- 统计：`counts.py` 的刷新语句已经是新口径（`chunk_count` 只数正文，另有 `question_count`、`paragraph_count`、`storage_bytes`、`processing_count`、`failed_count`、`content_updated_at`），`KnowledgeBaseOut` 直接读这些列。
- 改写模型已经改为读列：`paragraph_questions._kb_query_model`、`model_refs._base_refs`、建库时的写入、修改接口的清空（`NULLABLE_UPDATE_FIELDS`）、审计都已改完。
- `RetrievalDefaults.rewrite_query` 已加。设置页保存检索参数时，沿用库上表单里没有的项，开关不会被重置。
- 读出来就是真值的字段：
  - `KnowledgeBaseOut.last_eval`（`KbLastEvalOut`，读坏的 JSON 当没有）；
  - `HitOut.token_count`；
  - `EvalRunBriefOut.options`（从 `EvalRunOut` 挪上来，列表也带）；
  - `DocumentOut` 的 `attempts`、`stage_timings`、`build_started_at`、`ready_at`（读列，写入归 K-B2）；
  - `ParagraphOut.origin`（读列，写入归 K-B2）；
  - `MigrationOut.backfill_started_at`（读列，写入归 K-B3）。

**只有字段或占位、要第二步接上的**：

| 接口或字段 | 现状 | 归属 |
| --- | --- | --- |
| `GET /{kb_id}/usage` | `api/stats.py`，返回全 0 | K-B2 |
| `GET /{kb_id}/document-tags` | `api/stats.py`，返回 `[]` | K-B2 |
| `POST /{kb_id}/documents/batch` | `api/documents_admin.py`，501 `NOT_IMPLEMENTED` | K-B2 |
| `GET /{kb_id}/documents/{document_id}/download` | 同上，501 | K-B2 |
| `GET /{kb_id}/documents/{document_id}/chunks` | 同上，返回空页 | K-B2 |
| `GET /{kb_id}/documents` 的 `tags`、`source_type`、`expired` | 已收参数（`api/documents.py` 的 `DocumentListFilters` 依赖），没接进查询 | K-B2 |
| `GET /{kb_id}/terms` 的 `q` | 已收参数，没接 | K-B2 |
| `GET /api/admin/v1/iam/directory/users?ids=` | 只要求登录，1–100 个 id，返回 `[]` | K-B2 |
| `DocumentDetailOut` 的 `question_count`、三项手改计数 | 恒为 0；`chunk_count` 仍按旧口径数全部分块 | K-B2 |
| `TraceCandidateOut` 的 `route_scores`、`token_count`、`outcome`；`RetrievalTraceOut` 的 `rewrite`、`neighbor_ms`、`budget` | 默认空 | K-B3 |
| `EvalCaseOut.expected_paragraphs` | `[]` | K-B3 |
| `MigrationOut` 的 `rate_per_minute`、`eta_seconds`、`cost_cny` | 空 | K-B3 |
| `CandidatePreviewOut.paragraph_content` | 还在（决策 5 的去掉留给 K-B3 和 K-F3 一起改） | K-B3、K-F3 |

**端口和替身**：

- 用量：`ports.ModelHubPort.usage` 是 `UsageReader`，即 `summary`、`groups`，与 `ModelHubUsage` 同签名。
  - 测试替身是 `knowledge_fakes.FakeUsage`：`totals`、`rows[group_by]` 预设返回值，`queries` 记下收到的查询；合计用 `usage_totals(**values)` 造。
  - `check_usage_range` 在 `app.model_hub.admin` 里，import-linter 不许知识库直接导入。知识库的 `days` 上限 90，本身就不会超过 92 天。
- 下载：`ObjectStorage.presign_get_url(key, *, expires_in)` 已加，`FakeObjectStorage` 会记下签过的键。
  - `app/core/storage.py` 现在的 `presign_get_url` 不带 `ResponseContentDisposition`。下载要带原文件名，K-B2 需要给它加一个可选参数，这是改核心模块，改完在汇报里说明。

**前端**：

- `api/knowledge.ts`：
  - 新增 `getKbUsage`、`listDocumentTags`；
  - `listTerms` 的签名改为 `(kbId, cursor?, filter = {}, signal?)`，`filter.q` 用于搜索。
- `api/knowledgeDocuments.ts`：新增 `batchDocuments`、`getDocumentDownload`、`listChunks`，以及 `BATCH_DOCUMENTS_MAX`。
- `api/knowledgeRetrieval.ts`：新增类型 `TraceCandidateOut`、`CandidateOutcome`、`TraceRewriteOut`、`TraceBudgetOut`、`ExpectedParagraphOut`。
- `api/directory.ts`：新增 `resolveUserNames`，界面不直接调；以及 `USER_NAMES_BATCH_MAX`。
- `composables/useUserNames.ts`：
  - `useUserNames(ids?)` 返回 `{ nameOf, userOf, request }`；
  - 全局缓存，同一轮微任务里合并、去重，按 100 个一批查；
  - 查不到的记为 null、不再查，失败的下次重查；
  - 测试用 `resetUserNames()`。
- gen-api 之后，输出类型里带非空默认值的字段都变成必填，测试夹具要带上：
  - `DocumentOut.attempts`、`stage_timings`；
  - `DocumentDetailOut` 的四项计数；
  - `ParagraphOut.origin`；
  - `HitOut.token_count`、`TraceCandidateOut.token_count`；
  - `RetrievalDefaults.rewrite_query`；
  - `KnowledgeBaseOut` 的五项统计。
- 设置页的数值表单 `RetrievalKey` 已排除 `rewrite_query`，开关由 K-F2 加。

### 12.4 检索质量 A 部分（K-Q）

- **样本库**：`backend/tests/corpus/knowledge/` 下四个样本：`research_report`（5 页研报 PDF，含 1 页扫描页回放）、`word_manual`、`slides`、`wechat_article`，各有 `expect.yaml` 和回包 JSON。测试会把 socket 堵住，一联网就报错。`known_issues` 记录的是现有问题：问题还在时测试通过，修好后测试失败，提示把它改成正向的期望。反向验证过：分别关掉水印、标题去重、短段合并三条规则，对应有 3、2、10 个测试失败。
- **清洗统计**：`cleaning.clean_with_stats(blocks) -> (blocks, CleaningStats)`。`CleaningStats.dump()` 就是 `parse_report.cleaning` 的格式；`noise_warning(stats)` 在去掉的字符超过 30%（严格大于）时返回 `noise_high:<取整百分比>`。字符数不计空白，`page_edges`、`watermarks` 是删掉的行数。`clean()` 的行为不变。
- **对比报告**：`uv run --directory backend python scripts/knowledge_corpus_report.py [--dir 目录] [--no-save]`。回包放在文档旁边，命名为 `<文件名>.ocr.json` / `<文件名>.figures.json`；上一次的结果存在 `.local-corpus/.corpus-report.json`。
- **基线评测**：`uv run --directory backend python cli.py kb-eval-matrix --kb <id> [--yes]`。执行前打印要跑的组合和大致检索次数，等确认后才跑。只读：不建评测作业，不改 `last_eval`；计量用途记 `eval_run`。逻辑在 `scripts/kb_eval_matrix.py`，表格工具在 `scripts/text_table.py`。

### 12.5 样本暴露的现有问题（排进 K-Q2）

| # | 问题 | 位置 |
| --- | --- | --- |
| 1 | PDF 本地解析不认编号标题：标题和上下行接成一句，有文本层的页标题路径都是空的 | PDF 插件 |
| 2 | 有图的页页脚删不掉：chunk 阶段先插回图片描述再清洗，描述成了「末两行」 | chunk 阶段的顺序 |
| 3 | 空标题路径的短段会跨节合并：空路径是任何路径的前缀 | 短段合并规则 |
| 4 | 只有标题的页，标题段的路径为空：标题先出栈再成段 | 分块 |
| 5 | 部分页走 OCR 时，OCR 页上的标题会一直套到后面本地解析的页上 | OCR 合并 |
| 6 | Word 题注样式没有映射成 CAPTION：图注没并进描述的标题行，同一句标题出现两次 | docx 插件 |
| 7 | 表格前后的引导语、注释不并进表格段，各自成很短的段落；OCR 表题被并进上一段正文 | 分块 |
| 8 | 公众号样板文字（署名、「点击上方蓝字关注我们」「轻触阅读原文」等）没有清洗规则 | 清洗 |
| 9 | 正文里的全角标点被 NFKC 改成了半角（knowledge-v1 定的规则），管理后台显示的正文也是半角 | 维持现状（第 10 节第 6 条） |

K-Q2 在第二步合并之后开工：做 K-Q 的 B 部分（chunk 阶段改调 `clean_with_stats`，经 `merge_parse_report` 写进 `parse_report.cleaning`，加 `noise_high` 告警，前端补告警文案和「清洗去除 n 字」），并修第 1–8 条。每修一条，就把样本里对应的 `known_issues` 改成正向的期望。

### 12.6 第二步后端：检索、评测、换模型（K-B3）

- **拆文件**：`retrieval/service.py` 456 → 398 行，执行详情的组装搬到新文件 `retrieval/trace_build.py`（`Embedded`、`Ranked` 去掉了下划线，另有打包类 `Funnel`、`TraceParts`）。
- **候选去向**：按漏斗顺序判，候选停在哪一级就记哪一级：
  - `not_reranked`：融合名次在 `rerank_candidates` 之外，关掉重排时也算；
  - `below_threshold`：重排分低于阈值；
  - `merged`：同一段落里有排名更靠前的分块；
  - `top_n_cut`：段落去重后排在 top_n 之外；
  - `budget_cut`：在 top_n 以内，但超出了 token 预算；
  - `returned`：进入结果。
  
  候选按 RRF 名次排，最多 100 条（`TRACE_CANDIDATES_MAX`），详情一条 SQL 取齐。
- **预算**：`budget.used` 只算返回段落本身，不含邻段；评测不按预算截断，budget 为空。
- **改写**：
  - 开关取合并后的 `rewrite_query`；
  - 模型的优先级：请求里自选的 > 所有库都相同的 `knowledge_base.query_model_or_route`；
  - 降级原因：`no_model`、`timeout`、`error`（回包不合法时错误码为 `REWRITE_INVALID_OUTPUT`）。降级时 `rewritten_queries` 为空。
  - 库上开了改写、又配了模型时，评测作业和换模型的校验评测也会改写。
- **候选预览**：去掉了 `paragraph_content`。命中测试接口用 `retrieve_detailed`，预览直接取自 `RetrievalOutcome.details`，不再查第二次库。
- **评测**：用例的 `expected_paragraphs` 一页只查一次，摘要取正文前 240 字。和上次的差值不另设字段，前端用相邻两条成功作业的 metrics 相减。
- **换模型**：
  - `backfill_started_at` 只记第一次进入回填的时间，速率按整段时间平均；
  - `cost_cny` 经用量门面按 `space_backfill` 加库 id 汇总；列表里只有未结束的那条迁移给花费（每个库至多一条），已结束的看详情。
- `eval_synthesize.py` 的批量建用例改用 `eval_service.case_outs`，响应也带 `expected_paragraphs`。

### 12.7 第二步前端：命中测试、评测、换模型（K-F3）

- **组件**：
  - `HitTestParams.vue` 只剩折叠壳；参数表单拆成共享的 `RetrievalParamsForm.vue`，命中测试和评测的「带参数运行」共用。
  - 新增 `TagFilterSelect.vue`（`/document-tags` 多选，第一次展开才取）、`TraceRewrite.vue`、`QueryTermsEditor.vue`、`CandidateItem.vue`（展开时按段落 id 取全文，只取一次）。
  - 评测新增 `EvalTrend.vue`、`EvalRunParams.vue`、`ExpectedParagraphs.vue`。
  - 换模型新增 `MigrationProgress.vue`、`MigrationDrawer.vue`（点行打开，用 `getMigration` 取详情）。
- **改写开关**：三态，null 表示跟库默认。只有库上配了改写模型，或有 edit 的人自选了模型，开关才能打开；否则开关旁就近写「未配置改写模型」。
- **子查询的路**：`kw#2`、`v:1#2` 显示成「关键词 · 子查询 2」，原问题的路排在前面。
- **标签过滤**：只能从已有标签里选，选项后写文档数。
- **差值**：比例类指标写百分比（+3.3%），MRR 写三位小数。趋势图有两次以上成功的作业才画，数据是作业列表第一页（20 条），和后端只保留 20 条一致。
- **候选透视**：每页 20 条，计数在分页条。后端没给 `outcome` 时，`reverseDiagnosis.ts` 会自己推断。

### 12.8 第二步后端：知识库、文档、段落、IAM 查名（K-B2）

- **新文件**：`documents_query.py`（列表筛选与详情读数，从 `documents_service.py` 搬来）、`documents_batch.py`、`documents_files.py`（下载链接、分块列表）、`stats_service.py`（`/usage`、`/document-tags`）、`ingest/manual_edits.py`、`ingest/report_update.py`、`ingest/stage_timings.py`（阶段时间的纯计算）、`app/iam/directory_service.py`。
- **手工修改**：
  - 在线写入：改正文或标题路径时，只有原段落是 `parsed` 才改成 `edited`，`origin_sha` 记修改前的哈希；补段记 `added`；删 `parsed`、`edited` 的段落，把哈希追加进 `kb_document.removed_paragraph_shas`。
  - 重建：纯函数 `plan_manual_edits(drafts, manual)` 逐份草稿判断：命中删除记录就跳过；等于某个手改段落的 `origin_sha` 就换成手改版本；同一哈希出现多次时，一条记录只抵一份（删除用 Counter 计数，手改用 deque 排队）。`added` 的段落按原顺序接在末尾，没对上的计入 `overridden`。
  - 结果写进 `parse_report.manual = {kept_edited, kept_added, kept_removed, overridden}`。每次分块都写，首次入库时全为 0。`overridden > 0` 时加告警 `manual_overridden:<n>`。
- **`merge_parse_report(session, document_id, patch, *, warnings=None) -> bool`**：一条 UPDATE，用 jsonb 的 `||` 合并顶层键。`warnings` 按告警码替换，值为 None 时只删不加。只执行，不提交。
- **阶段时间**：
  - 第一次认领时记 `started_at`、`runs=1`；租约过期或可重试错误后再认领，`runs + 1`；分批续跑不算重跑。
  - `advance_stage`、`complete_document` 时记 `finished_at`、`ms`。
  - 重试、重建时清空 `stage_timings`，`build_started_at` 置为现在。FAQ、网页导入在第一次认领时用 `coalesce` 补上 `build_started_at`。
- **统计刷新**：重试、重建、改标签和有效期、批量操作、阶段失败之后都刷新。OCR 阶段自己处理失败，所以 `run_claimed_stage` 在 work 返回后多查一次文档是否失败（多一条小查询）。
- **文档接口**：
  - 列表：`tags` 用 `&&` 走 GIN 索引；`expired=false` 包含没有设有效期的文档。
  - 标签统计：一条 `unnest` 加 `GROUP BY`，最多 200 个。
  - 批量：先共享锁住知识库，再按 id 排序一次 `FOR UPDATE`。启停、删除各用一条 UPDATE 改在线分块和向量，不走循环。审计只记一条，summary 是 `{action, count, failed}`。处理中的文档也能启停，和单个文档的接口一致；加标签后超过 20 个时返回 `DOCUMENT_TAG_INVALID`。
  - 下载：预签名 300 秒；`core/storage.presign_get_url` 加了可选的 `filename`，签进 `ResponseContentDisposition`，ASCII 兜底并带 RFC 6266 的 `filename*`。
- **术语搜索**：`q` 先 fold，主词用 LIKE 包含匹配，同义词用 `EXISTS (… unnest(synonyms) …)`。`%`、`_` 按字面匹配（`paging.contains_pattern`）。
- **IAM 查名**：复用存储端口已有的 `list_users_by_ids`（不含已删除，含停用），追加了契约用例；返回按请求顺序、去重，不含邮箱。

### 12.9 第二步前端：知识库、文档、术语、设置（K-F2）

- **页头读数**：按第 5.1 节，评测过才显示 Recall@5、MRR，最后是近 30 天花费（悬停按用途列出）。原来的「向量空间」读数去掉了。没有 view 的人（只有 manage_any）不请求 `/usage`。列表里「换模型中」挪到状态列，向量空间下面一行写「模型名 · 维度」。
- **批量**：处理完后，没处理成的文档保持勾选，批量条显示「n 个未处理」，悬停逐条列出原因；勾选一变就消失。失败原因先找 `kbDocuments.batch.reasons.<CODE>`，再找 `errors.<CODE>`，都没有就显示码。
- **下载**：只读用户也能下载，所以操作列人人都有；选择列和写操作只给有 edit 的人。
- **重建确认**：重新解析一律确认，有手改时追加「手工修改过的 n 段，源文件里对应内容变了的会被覆盖」。重新分块只在有手改时确认，点击前先取一次文档详情来算。设置里重新解析的确认框按库的外发和图片理解设置写费用。
- **设置**：查询改写开关旁边写费用后果；开着开关却没选模型时，保存会被拦下。
- **文档详情的花费**：取近 90 天（接口上限）；OCR、图片识别的花费已经在解析报告里，这里不重复。
- **FAQ 导入**：粘贴或 CSV 解析出的行接在已有行后面，超过 500 条丢弃并提示。有表头按表头认列，中英文都认；没有表头时按「问题、答案、相似问法、分类」的顺序。CSV 先按 UTF-8 读，失败再按 GB18030。
- **单个文档的启停**：处理中时仍然锁着，保持原逻辑（后端单个接口允许处理中启停，前端没放开）。
- `DocumentsTab.test.ts` 正好 400 行，再加用例要先拆文件。`catalog.test.ts` 的审计动作总数写死为 100。

### 12.10 检索质量 B 部分与解析修复（K-Q2）

第 12.5 节的第 1–8 条都已修复，样本里对应的 `known_issues` 都改成了正向的期望。新增一条 known_issue：PDF 里不带编号的标题（如「风险提示」）仍然认不出，要按字号判断，留到以后。幻灯片式 PDF 例外：每页取一行作页标题，分段按页断开（2026-12-22，knowledge-figures-v1.md 第 8.4 节）。第 9 条（NFKC 把全角标点改成半角）定为维持现状，见第 10 节第 6 条。

- **拆文件**：
  - `chunking.py` 拆出 `ingest/packing.py`（`split_sentences`、`pack`、`split_table`）；
  - `chunk_stage.py` 拆出 `ingest/version_rows.py`（`VersionRows`、`build_version_rows` 等，新增 `prepare_blocks`），467 行降到 374 行；
  - 原模块仍转出这些名字。
- **B 部分**：`prepare_blocks` = `clean_with_stats` + 插回图片描述，统计结果放进 `VersionRows.cleaning`。`_write_version` 在 `save_manual_plan` 之后调 `merge_parse_report(..., {"cleaning": ...}, warnings={"noise_high": noise_warning(stats)})`。`cleaning` 新增 `boilerplate` 键（删掉的样板文字行数）。
- **各条修法**：
  1. **PDF 编号标题**（`parsing/numbered_headings.py`）：认「第一章/篇/部分」「第一节」「一、」「（一）」「1.1–1.1.1.1」。层级在全部页读完后，按文档里实际出现过的编号种类排。以下几种不认：超过 40 字的、含句内标点的、以冒号结尾的、一级的「1.」、编号后紧跟单位的（如「2.5 亿元」）、目录行、表格行。
  2. **先清洗再插回**：清洗时 FIGURE 块原样保留，插回的描述只经过 `normalize_blocks`。因此清洗统计只算原文。
  3. **短段合并**：空标题路径只和空路径合并。
  4. **只有标题的段**：路径里包含它自己，先成段再出栈。
  5. **OCR 页的标题**：只作用于 OCR 页。`build_paragraphs(..., ocr_pages=)` 在回到本地解析的页时，把 OCR 页上压进去的标题出栈。`ocr_merge.py` 没改。
  6. **docx 题注**：Caption、题注样式（含沿 basedOn 继承的）都映射成 CAPTION；图注和标题比较之前先做 NFKC。
  7. **表格的前后邻段**：紧挨表格之前的表题并进表格段；表格之后的短段先并进表格；表格前的引导语向后并进表格；`split_table` 把表格前不含竖线的说明行算进表头。
  8. **公众号样板文字**（`ingest/boilerplate.py`）：只删整行就是样板句的行（署名、引导关注、文末界面文字），超过 80 字的行、表格、代码都不看；句子里提到这些话的不删。
- **已有文档要重新处理才生效**：PDF 标题和 docx 题注要重新解析；清洗和分段规则重新分块就生效。分段变了，段落的 `content_sha` 也会变。手改过的文档重建时可能出现 `manual_overridden`，按 `content_sha` 继承的启停和关联问题也可能丢一部分。
- **已知误认**：日期开头的短行（如「12.31 前完成申报」）可能被当成「1.1」级标题。
- 测试依赖：`pyyaml` 已显式加进 backend 的 dev 依赖。

### 12.11 研报 PDF 走查后的修复（2026-12-22）

用一份 35 页、PPT 导出的研报 PDF 在本地真实后端上走了一遍管理后台，修了这几处：

- **幻灯片式 PDF**：每页一段、各带页标题，见 knowledge-figures-v1.md 第 8.4 节。
- **命中卡片**：先显示命中的那一块（`HitOut.matched_chunks`），见第 5.5 节。
- **平台没配默认模型时写「未配置」**：
  - 原来没配 `KNOWLEDGE_OCR_DEFAULT_ROUTE`、`KNOWLEDGE_RERANK_DEFAULT_ROUTE`，库上也没选时，选择框照样写「默认」，结果扫描页一直没识别、命中测试一直「未重排」。
  - 新增 `GET /knowledge-bases/model-defaults`，返回三个默认模型配没配。新建弹窗、设置页、命中测试参数面板据此写「默认」或「未配置」。
- **跳过 OCR 时写明原因**（knowledge-v1.md 第 4.4 节）：
  - 原来只写「第…页未识别」，现在后面跟一条「OCR 不可用：解析模式为仅本地」或「OCR 不可用：未配置 OCR 模型」；
  - auto 模式没有 OCR 路由、所有页都要 OCR 时，失败码从 `OCR_REQUIRED` 改成 `OCR_UNAVAILABLE`；
  - `OCR_REQUIRED` 的文案原来是「需要 OCR，但知识库没有开启外发解析」，可仅本地模式和外发开关无关，改成「需要 OCR」，原因看 `error_detail`；
  - 已经处理过的文档要重新解析，警告才会带上原因。
