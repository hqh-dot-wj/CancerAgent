# 知识库与混合检索基座 v2（完全体）实现设计

承接 [knowledge-v1.md](knowledge-v1.md)、[knowledge-figures-v1.md](knowledge-figures-v1.md) 与 [admin-knowledge-v1.md](admin-knowledge-v1.md)，在不引入任何本地自托管重模型的前提下（全部解析、视觉、向量、重排、对话模型统一经 `model_hub` 网关调用外部 API），把知识库与混合检索基座补齐为企业生产级完全体，并提供**可视化倒序诊断与原地反向修补手术台**。

## 0 核心目标与能力全景

| 板块 | 核心能力 | 关键不变式 |
| --- | --- | --- |
| 1. 权限与时效治理 | 激活 `access_controlled` 运行时与 IAM `resource_grant`（含部门树）求交；文档新增 `tags` 标签与 `expires_at` 有效期 | 受控库无 `use` 权限绝不可检索；过期文档默认自动排除（命中测试可显式开启排查） |
| 2. 同义词与分词降噪 | `kb_term` 增加 `synonyms` 同义词组；`TermTrie` 构建等价类，查询侧 `build_tsquery` 双向零延迟展开；长问句口语泛词安全降噪 | 同义词同时纳入前缀树保护不被拆碎；存量 `tsvector` 无需膨胀，展开只在查询侧 |
| 3. 段落在线治理与反向关联问题 | 段落独立启停、单段在线编辑纠偏（增量重算写集合全空间向量）、手工增删段落；激活 `ChunkSourceType.QUESTION (1)` 关联问题索引（手工绑定 + AI 反向生成），重建文档按 `content_sha` 自动继承 | 调外部向量 API 期间不持数据库锁；写库遵循「先共享锁知识库写集合、再排他锁文档」防死锁且不破坏蓝绿换模型完整性 |
| 4. 多源导入扩展 | 本地 `.csv` / `.tsv` 解析插件（自动编码探测 + Markdown 表头继承）；FAQ 问答对结构化直导；受控网页 URL 导入与内容哈希增量刷新 | 网页抓取统一走 `SafeHttpClient`（防 SSRF、DNS 钉扎、限长）；网页刷新哈希未变时不触发重切与重算向量 |
| 5. 混合检索进阶 | `neighbor_window` 前后相邻段落上下文窗口补全；可选轻量云 API 查询改写 / 复合子问题拆解多路融合；候选详情增强（分块摘要、来源类型、匹配关联问题） | 邻段补全一次批量 SQL 完成，不改变命中段落 `content_sha`（评测零破坏）；查询改写异常或超时自动降级原查询 |
| 6. 评测飞轮与回流池 | 按文档均匀抽样段落调云 API 合成候选评测题 + 批量建用例；`kb_missed_query` 零命中/低分问题自动聚合回流池 | 回流池同库同规范化问题对 `open` 状态幂等累加频次，防重复刷表 |
| 7. 检索逆向诊断手术台 | 管理后台五级倒序诊断视图（输出段落 ◀ 重排截断 ◀ RRF 融合 ◀ 双路召回与同义词 ◀ 源段落与关联问题），支持原地调阈值、补同义词、反向绑关联问题、在线改段落、固化评测集 | 组件单文件 ≤ 400 行，中英文 i18n 键严格一致，按钮按 `kbAllows(kb, 'edit')` 守卫 |

---

## 1 数据模型演进（迁移 `20261221_0007`）

### 1.1 `kb_document` 新增列

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `source_type` | `varchar(16)` | `'file'`（默认）/ `'faq'` / `'web'`，带 CHECK 约束 `ck_kb_document_source_type` |
| `source_url` | `varchar(2048) null` | `source_type = 'web'` 时的来源 URL |
| `tags` | `varchar(64)[]` | 业务标签列表（NFC、去重，单标签 ≤ 32 字，单文档 ≤ 20 个），GIN 索引 `ix_kb_document_tags` |
| `expires_at` | `timestamptz null` | 过期时间；非空且 `<= now()` 时检索默认过滤 |

### 1.2 `kb_paragraph` 新增列

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `enabled` | `bool` | 段落级启停标志，默认 `true`。实际分块与向量 `enabled = document.enabled AND paragraph.enabled` |

### 1.3 `kb_term` 新增列

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `synonyms` | `varchar(64)[]` | 同义词列表，每项经 `normalize_term` 校验，去重且不含主词本身，最多 16 个 |

### 1.4 新增表 `kb_missed_query`（待优化 / 零命中回流池）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `uuid` | UUIDv7 主键 |
| `kb_id` | `uuid` | 外键 `knowledge_base.id`（`ON DELETE CASCADE`） |
| `query_norm` | `varchar(500)` | 规范化查询键（`fold(query)`） |
| `query_text` | `varchar(500)` | 最近一次原始查询文本 |
| `source` | `varchar(16)` | `'runtime'` / `'hit_test'` |
| `status` | `varchar(16)` | `'open'` / `'resolved'` / `'ignored'` |
| `hit_count` | `int` | 最近一次命中段落数 |
| `top_score` | `double precision null` | 最近一次最高得分（优先重排分，否则 RRF 分） |
| `occurrences` | `int` | 累计触发次数 |
| `last_seen_at` | `timestamptz` | 最近触发时间 |
| `created_at`、`updated_at` | `timestamptz` | 时间戳 |

- 部分唯一索引 `uq_kb_missed_query_open`：`(kb_id, query_norm) WHERE status = 'open'`。
- 列表索引 `ix_kb_missed_query_kb_status_seen`：`(kb_id, status, last_seen_at DESC)`。

---

## 2 新增与扩展 HTTP 接口（前缀 `/api/admin/v1/knowledge-bases`）

读接口要 `view`，写接口要 `edit`：文档、段落、术语、回流池路由用 `api/bases.py` 的 `ViewableKb`、`EditableKb`，命中测试和评测路由用 `api/retrieval.py`、`api/eval.py` 各自的守卫。合成评测不写库，但要调对话模型、产生费用，也要 `edit`。下文 `…` 代表 `/{kb_id}/documents/{document_id}`。

### 2.1 文档元数据与多源导入（`api/documents.py`、`api/sources.py`）

- `PATCH …`：`DocumentUpdateIn` 改 `tags`、`expires_at`，至少传一项。`expires_at` 显式传 `null` 表示清空；`tags` 不能传 `null`，清空传 `[]`。不重建分块和向量，检索立即按新值过滤。
- `POST /{kb_id}/documents/faq`：`FaqImportIn` 含 `name`、`items`（1~500 条，每条 `question`、`similar_questions` ≤ 15 条、`answer`、`category` 可空）、`tags`、`expires_at`。直接写段落和 `BODY + QUESTION` 分块，文档从 `embed` 阶段开始，投递 `embed_document`。
- `POST /{kb_id}/documents/web`：`WebImportIn` 含 `url`、`name`（可空）、`tags`、`expires_at`。知识库没开 `allow_external_parse` 时 400 `WEB_REQUIRES_EXTERNAL_PARSE`，并记一条拒绝审计；抓取后存对象存储，投递 `parse_document`。
- `POST …/refresh`：只对网页来源、状态为 ready 或 failed 的文档。返回 `WebRefreshOut`（`document`、`changed`）：ready 且内容哈希没变时 `changed=false`，不投递任务；否则覆盖原文件，从 parse 阶段重建，旧版本照常检索。
- 上传扩展名加 `.csv`、`.tsv`（`file_types.py`，前端 `UPLOAD_EXTENSIONS` 同步）。
- `DocumentOut` 加 `source_type`、`source_url`、`tags`、`expires_at`；`ParagraphOut` 加 `enabled`、`question_count`。

### 2.2 段落在线治理与关联问题（`api/paragraphs.py`）

- `POST …/paragraphs`：`ParagraphCreateIn`（`title_path` ≤ 8 层、每层 ≤ 200 字，`content` ≤ 16000 字），追加到就绪文档末尾，同步写齐写集合向量。
- `PATCH …/paragraphs/{paragraph_id}`：`ParagraphUpdateIn` 的 `title_path`、`content`、`enabled` 至少传一项，传了的不能是 `null`。只改 `enabled` 时不调向量模型。
- `DELETE …/paragraphs/{paragraph_id}`：文档只剩一段时 409 `LAST_PARAGRAPH_PROTECTED`。
- `GET …/paragraphs/{paragraph_id}/questions`：要 `view`。
- `POST …/paragraphs/{paragraph_id}/questions`：`questions` 1~20 条，每条 ≤ 300 字，同步向量化；和已有问题折叠后相同的跳过。
- `POST …/paragraphs/{paragraph_id}/questions/generate`：`ParagraphQuestionsGenerateIn`（`model_or_route`、`count` 1~8 默认 3、`save` 默认 `true`），返回生成的 `questions` 和已保存的 `saved`；`save=false` 只预览。
- `DELETE …/paragraphs/{paragraph_id}/questions/{chunk_id}`。
- 段落列表仍是 `GET …/paragraphs`（`api/documents.py`）。

### 2.3 术语同义词（`api/terms.py`）

- `POST /{kb_id}/terms`：`TermsAddIn` 是 `terms: list[str]`（1~200 条，每条可写成 `主词 = 同义词1, 同义词2`）加可选的 `synonyms: dict[str, list[str]]`（键是主词，只合并到本次 `terms` 里出现的主词）。返回新增的项，已有的主词跳过。
- `PATCH /{kb_id}/terms/{term_id}`：`TermUpdateIn` 的 `synonyms`（≤ 16 个）整组替换。规范化后和原来一样时不改版本号、不投递、不记审计；变了才 `term_version + 1`，投递 `retokenize_knowledge_base`。
- `TermOut` 加 `synonyms`。

### 2.4 检索、合成评测与回流池

- `POST /{kb_id}/hit-test`（`api/retrieval.py`）：
  - `RetrievalOptions` 加 `neighbor_window`（0~3）、`tags`（≤ 20 个，任一匹配）、`include_expired`、`rewrite_query`、`query_model_or_route`；
  - `HitOut` 加 `context_before`、`context_after`、`matched_questions`；
  - `RetrievalTraceOut` 加 `expanded_terms`、`rewritten_queries`，`options` 里多出 `tags`、`include_expired`、`rewrite_query`；
  - `HitTestOut` 加 `candidate_previews`：每个候选分块的文档、标题路径、`source_type`、前 240 字摘要和所属段落全文，供逆向诊断用；
  - 没有 `record_missed` 参数：回流池由命中测试页的「记入待优化」按钮调 `POST missed-queries` 写入。
- 知识库的 `retrieval_defaults` 加 `neighbor_window`（默认 0），设置页可改。
- `POST /{kb_id}/eval-cases/synthesize`（`api/eval.py`）：`EvalSynthesizeIn`（`model_or_route`、`count` 1~30 默认 10），返回候选题，不入库。
- `POST /{kb_id}/eval-cases/batch`：`EvalCasesBatchIn`（`cases` 1~50 条 `EvalCaseIn`），201 返回新建的用例。
- 回流池（`api/missed.py`）：`GET /{kb_id}/missed-queries`（可按 `status` 筛，游标分页）、`POST /{kb_id}/missed-queries`（`MissedQueryRecordIn`：`query`、`hit_count`、`top_score`、`source` 默认 `hit_test`）、`PATCH /{kb_id}/missed-queries/{item_id}`（改 `status`）、`DELETE /{kb_id}/missed-queries/{item_id}`。

### 2.5 内部接口与错误码

- `RetrievalRequest` 加 `principal`（给出时，受控库按 IAM `use` 求交过滤）和 `history`（查询改写用的最近几轮对话）。命中测试不传 `principal`，靠 `view` 守卫。
- 新错误码（`errors.py`）：`PARAGRAPH_NOT_FOUND`、`PARAGRAPH_QUESTION_NOT_FOUND`、`MISSED_QUERY_NOT_FOUND`、`LAST_PARAGRAPH_PROTECTED`、`PARAGRAPH_CONTENT_EMPTY`、`PARAGRAPH_QUESTION_INVALID`、`DOCUMENT_TAG_INVALID`、`FAQ_ITEMS_INVALID`、`WEB_REQUIRES_EXTERNAL_PARSE`、`DOCUMENT_NOT_WEB_SOURCE`、`WEB_FETCH_FAILED`、`MODEL_TARGET_REQUIRED`、`SYNTHESIZE_NO_PARAGRAPHS`。

---

## 3 文件划分（后端 ≤ 500 行、前端 ≤ 400 行）

前端行数按 ESLint 的口径，不计空行和注释；后端按原始行数。

- 后端新增（`backend/app/knowledge/`）：
  - 段落治理：`paragraphs_service.py`（增、改、启停、删）、`paragraph_questions.py`（关联问题的列出、绑定、生成、删除）、`paragraph_chunks.py`（两者共用的分块构造、多空间向量化与加锁）、`api/paragraphs.py`、`schemas/paragraphs.py`；
  - 多源导入：`sources_common.py`、`sources_faq.py`（FAQ 直导）、`sources_web.py`（网页导入与刷新）（原 `sources_service.py`，第一步拆开，见 knowledge-admin-v2.md 第 1.1 节）、`api/sources.py`、`schemas/sources.py`、`ingest/parsing/plugins/csv_table.py`；
  - 检索：`retrieval/neighbors.py`（邻段补全）、`retrieval/query_rewrite.py`（查询改写与子问题拆解）；
  - 评测与回流池：`eval_synthesize.py`、`schemas/eval_v2.py`（合成与批量接口挂在原有的 `api/eval.py`）、`missed_service.py`、`api/missed.py`、`schemas/missed.py`；
  - 迁移：`backend/migrations/versions/20261221_0007_knowledge_v2.py`。
- 后端改动：
  - `tables.py`、`enums.py`、`errors.py`、`file_types.py`、`router.py`；
  - `ports.py`、`deps.py`：网页抓取端口 `WebFetcher` 和生产实现；
  - `documents_service.py`：元数据 PATCH，段落列表带关联问题数；
  - `terms_service.py`、`text/terms.py`、`text/lexemes.py`：同义词、等价类、查询展开、口语壳词；
  - `ingest/chunk_stage.py`：重建时继承段落启停和关联问题；
  - `vectors/writer.py`：段落级启停，文档启用时保留停用的段落；
  - `retrieval/` 下 `candidates.py`、`details.py`、`models.py`、`scope.py`、`service.py`、`trace.py`；
  - `schemas/` 下 `common.py`、`documents.py`、`retrieval.py`、`terms.py`。
- 前端新增（`frontend/apps/admin/src/`）：
  - `api/knowledgeParagraphs.ts`；
  - `views/knowledge/documents/`：`DocumentMetaBar.vue`（来源地址、标签、过期时间）、`FaqImportDialog.vue`、`WebImportDialog.vue`、`ParagraphEditDialog.vue`（新增和编辑共用）、`ParagraphQuestionsDialog.vue`（列出、手工添加、AI 生成、删除关联问题）；
  - `views/knowledge/retrieval/`：`ReverseDiagnosisPanel.vue`、`reverseDiagnosis.ts`、`BindQuestionDialog.vue`；
  - `views/knowledge/terms/TermSynonymsDialog.vue`；
  - `views/knowledge/eval/`：`EvalSynthesizeDialog.vue`、`MissedQueriesSection.vue`。
- 前端改动：
  - `views/knowledge/tabs.ts`、`bases/KbTabs.vue`：跨页签的诊断跳转（`provideDiagnoseBridge`）；
  - `retrieval/` 下 `HitTestTab.vue`、`HitTestParams.vue`、`HitResults.vue`、`HitCard.vue`、`TraceDetail.vue`、`retrievalOptions.ts`；
  - `documents/` 下 `DocumentsTab.vue`、`DocumentToolbar.vue`、`DocumentTable.vue`、`DocumentRowActions.vue`、`DocumentDrawer.vue`、`ParagraphList.vue`、`ParagraphItem.vue`；
  - `terms/TermsTab.vue`、`terms/terms.ts`，`eval/EvalTab.vue`、`eval/EvalCaseSection.vue`，`settings/numberFields.ts`、`settings/settingsForm.ts`；
  - `api/knowledge.ts`、`api/knowledgeDocuments.ts`、`api/knowledgeRetrieval.ts`，`components/audit/catalog.ts`；
  - `locales/` 下 audit、kbBases、kbDocuments、kbRetrieval、knowledge。
- 和原计划的差别：
  - 逆向诊断只有一个组件 `retrieval/ReverseDiagnosisPanel.vue`，里面包含五级漏斗、候选透视、原地调阈值、补同义词、绑问题入口和「记入待优化」，判定与读数的纯函数在 `reverseDiagnosis.ts`。计划里的 `ReverseDiagnosisBar.vue`、`CandidateInspector.vue` 没有单独做：拆成诊断漏斗与候选透视两个组件，留到下一轮（knowledge-admin-v2.md）。
  - `documents/` 下计划的 `DocumentMetaEditor.vue`、`ParagraphQuestionsDrawer.vue`，实际是 `DocumentMetaBar.vue`、`ParagraphQuestionsDialog.vue`。
- 测试文件见第 4 节。

## 4 验收

每条后面是覆盖它的测试。后端测试在 `backend/tests/`，前端测试在 `frontend/apps/admin/src/views/knowledge/`（另注明的除外）。

### 4.1 权限与时效治理

- 检索服务带上 `principal` 时，未授权的员工同时检索公开库和受控库，只拿到公开库的段落；给他所在部门授 `use` 后，第一条是受控库的段落。`integration/test_knowledge_retrieval_v2_pg.py`（直接调 `RetrievalService`）
- 过期文档默认不返回，`include_expired=true` 时能召回。同上
- `tags=["VIP"]` 时命中带这个标签的文档。同上
- `PATCH` 文档后返回新的 `tags`、`expires_at`。`integration/test_knowledge_sources_api_pg.py`
- FAQ 导入的标签去重：`["HR", "考勤", "HR"]` 存为 `["HR", "考勤"]`。同上
- `PATCH` 文档要 `edit`。`security/test_knowledge_bases_guards.py`
- 文档表显示业务标签，详情抽屉显示来源地址。`documents/DocumentsV2.test.ts`

### 4.2 同义词与分词降噪

- `主词 = 同义词1, 同义词2` 行内写法能解析；同一主词出现多次时同义词合并；`synonyms` 字典并入对应主词；全角逗号也能分隔。`unit/test_knowledge_terms_normalize.py`
- 同义词按等价类传递（红冲 = 费用冲销，费用冲销 = 冲账，查冲账也展开另两个）；`build_tsquery` 里带上展开词。同上
- 句子里还有别的实义词时，「一下」「帮我」这类口语壳词不进查询词；只剩壳词时保留。同上
- 接口：行内写法新增后返回主词和同义词，`term_version` 变为 1 并投递重算词位；`PATCH` 的同义词规范化后不变（含主词本身）时不升版本、不投递；改了之后版本 +1、投递，并记 `knowledge.term.update` 审计。`integration/test_knowledge_terms_api_pg.py`
- `PATCH /terms/{term_id}` 要 `edit`：匿名 401，无权 404，只读 403。`security/test_knowledge_terms_guards.py`、`security/test_knowledge_bases_guards.py`
- 前端：含 `=` 的行整行保留不按逗号拆，主词重复（含全角 `＝`）的行去掉；同义词按换行、逗号、顿号拆分并去重。`terms/terms.test.ts`
- 前端：术语表显示同义词，「同义词」弹窗带出已有值，保存时提交新列表。`terms/TermsTab.test.ts`

### 4.3 段落在线治理与关联问题

测试用的知识库写集合里有两个空间。

- 在线改正文和标题路径后，用新正文里的词做命中测试，第一条就是这一段。`integration/test_knowledge_paragraphs_api_pg.py`
- 停用段落后命中测试不再返回它；整篇文档停用再启用，这一段仍是停用。同上
- 手工追加一段返回 201；删到只剩一段时 409 `LAST_PARAGRAPH_PROTECTED`。同上
- 手工绑定一条和原文措辞不同的问法后，用这条问法检索，第一条是原段落，返回的是段落正文。同上
- AI 生成（`save=true`）保存 2 条；这一段共 3 条关联问题，段落列表里 `question_count` 为 3；删掉 1 条后剩 2 条。同上
- `build_version_rows` 按段落 `content_sha` 继承停用状态和关联问题（直接调分块函数，不经 worker）。同上
- 列关联问题要 `view`，增、改、删段落和绑定、生成、删除关联问题要 `edit`：匿名 401，无权 404，库不存在 404，只有 `knowledge.manage_any` 的 403，只读用户写 403。`security/test_knowledge_paragraphs_guards.py`
- 前端：文档详情抽屉可编辑时，打开关联问题弹窗能看到已有问法，手工添加时提交 `addParagraphQuestions`。`documents/DocumentsV2.test.ts`

### 4.4 多源导入

- CSV：GB18030 编码能解出；超过 50 行拆成两个表格块，每块都带表头。`unit/test_knowledge_csv_and_web.py`
- TSV：带 UTF-8 BOM 能解出。同上
- 上传扩展名包含 `.csv`、`.tsv`。`unit/test_knowledge_parsing_registry.py`
- 生产网页抓取器拒绝 `127.0.0.1`、`169.254.169.254`、`localhost` 和 `file://`。`unit/test_knowledge_csv_and_web.py`
- FAQ 导入：201，`source_type=faq`，`stage=embed`，只投递 `embed_document`；跑完向量化后文档 ready、1 个段落；用相似问法检索，返回的是标准答案。`integration/test_knowledge_sources_api_pg.py`
- 网页导入：没开 `allow_external_parse` 时 400 `WEB_REQUIRES_EXTERNAL_PARSE`；开了之后用 `<title>` 作文档名（`.html`），`source_type=web`，`source_url` 为原地址。同上
- 网页刷新：内容没变时 `changed=false`，不投递任务；内容变了 `changed=true`，投递 `parse_document`。同上
- 前端：网页来源的行有「刷新网页」，内容没变时提示「网页内容无变化」；导入问答、导入网页弹窗提交的请求体。`documents/DocumentsV2.test.ts`

### 4.5 混合检索进阶

- `neighbor_window=1`、`top_n=1` 时命中中间一段，`context_before`、`context_after` 分别是前后一段。`integration/test_knowledge_retrieval_v2_pg.py`
- 查询改写：模型返回两条子查询时，`trace.rewritten_queries` 就是这两条，路名里出现 `#2`；网关报错时 `rewritten_queries` 为空，仍命中原段落。同上
- 前端：命中卡片显示命中的关联问法和上下文邻段。`retrieval/reverseDiagnosis.test.ts`
- 前端：设置页改了检索默认值时，整份 `retrieval_defaults` 带上 `neighbor_window` 一起提交。`settings/settingsForm.test.ts`

### 4.6 评测飞轮与回流池

- 合成：两篇文档、`count=2` 时，两道题分别来自两篇文档。`integration/test_knowledge_eval_v2_and_missed_pg.py`
- 批量保存返回 201 和 2 条用例；同一批再提交返回空列表，不重复入库。同上
- 回流池：同一问题（首尾空白不同）在 open 时只累加，id 不变，`occurrences` 为 2，`top_score` 更新为最近一次；标为 resolved 后 open 列表为空；再登记同一问题时新建一条 open，`occurrences` 为 1；删除返回 204。同上
- 合成、批量保存要 `edit`；回流池列表要 `view`，登记、改状态、删除要 `edit`。`security/test_knowledge_retrieval_guards.py`
- 前端：命中测试页「记入待优化」提交 `query`、`hit_count`、`top_score`（第一条的重排分，没有时取 RRF 分）和 `source=hit_test`。`retrieval/reverseDiagnosis.test.ts`
- 前端：待优化问题池点「逆向诊断」后，命中测试页用这个问题检索；「标为已解决」提交 `resolved`。同上

### 4.7 检索逆向诊断手术台

- 候选分三类：所属段落在结果里的为保留，重排分低于阈值的为过滤，其余为截断；建议阈值向下取到两位小数（0.548 取 0.54）；漏斗各级读数（输出数、top_n、重排数、阈值过滤数、融合数、分词数、关联问题命中数）。`retrieval/reverseDiagnosis.test.ts`
- 面板显示「阈值过滤 1」；点「设为重排阈值并重跑 (0.54)」后按 `rerank_threshold=0.54` 重跑；「存为库默认参数」提交 `retrieval_defaults` 并通知详情页刷新；在召回级点分词标签补同义词，提交 `红冲 = 红字冲销`。同上
- 待优化问题池的表格列能渲染（`probeTableColumns` 无失败）。同上

### 4.8 跨板块

- 迁移：在 `20261221_0006` 上插入老数据后升级，文档 `source_type='file'`、`tags=[]`、`expires_at` 为空，段落 `enabled=true`，术语 `synonyms=[]`；降级后 v2 的列和 `kb_missed_query` 表都去掉；再升级后表结构和 ORM 无差异。`integration/test_knowledge_migration_pg.py`
- 审计目录列出全部 73 个动作，每个都有分类和文案（含 v2 新增的动作）。`frontend/apps/admin/src/components/audit/catalog.test.ts`

### 4.9 测试没覆盖的

- FAQ 导入、网页导入、网页刷新三个接口没有逐级的守卫测试，只在 `security/test_iam_route_coverage.py` 里确认挂了守卫。
- 标签过滤没有验证不带标签的文档被排除；邻段补全没有验证跨顶层章节时不拼接。
- 关联问题和段落改写写入迁移目标空间的向量没有单独断言；重建继承只测了分块函数，没有走完整的 worker。
- 前端：段落新增、编辑、启停、删除，AI 生成关联问题，文档标签和过期时间的保存，AI 合成评测弹窗，命中测试里的绑定问法弹窗，都没有组件测试。

## 5 实现记录

设计没写细、实现时定下的做法。

### 5.1 权限与时效

- 受控库过滤在 `retrieval/scope.py`：`access_controlled = false` 或 `visible_condition(principal, use)` 为真才参与。后者包括所有者、全类型权限和授权表；`principal.group_ids` 含上级部门，部门授权向下继承。
- 过期判断在 SQL 里用 `expires_at > now()`；标签过滤用数组重叠，任一标签匹配即可。两者都加在候选回表的同一处（`retrieval/candidates.py` 的 `_visible`），和段落 `enabled` 一起。
- 标签规范化：NFC、去首尾空白、去重保序，单个 ≤ 32 字、每篇 ≤ 20 个，含控制字符或不可见字符时 400 `DOCUMENT_TAG_INVALID`。检索参数里的 `tags` 用同一套规则。
- 文档元数据 PATCH 只在值真的变了时记 `knowledge.document.update` 审计，摘要只列改了哪些字段。

### 5.2 同义词与分词

- 同义词也加进术语前缀树，分词时不会被拆开。所以改同义词也要 `term_version + 1` 并重算词位；`tsvector` 里不写展开词，展开只在查询侧。
- 等价类按连通分量合并：A = B、B = C 时三者互为同义词。多库一起检索时合并各库的术语和等价类。
- 查询词上限：基础词仍是 32 个，加上展开词总共不超过 48 个。
- 口语壳词只在查询侧剔除，不改词表和 `ANALYZER_VERSION`：「一下」「告诉」「帮我」「帮忙」「麻烦」「请问一下」「想知道」「请问下」。登记成术语的不剔除，句子里只剩壳词时也不剔除。
- 行内写法的分隔符是 `=`；同义词之间可用半角或全角逗号、顿号、分号。同一主词在一批里出现多次时同义词合并，超过 16 个整批 400 `TERM_INVALID`。

### 5.3 段落治理与关联问题

- 防死锁顺序：先在锁外算向量（`embed_texts_for_spaces` 建好分区后先提交事务，再调向量模型），再共享锁知识库读写集合、排他锁文档。加锁后发现写集合多了空间，就释放锁补算缺的空间，再加一次锁。
- 只改 `enabled` 走单独路径：不调向量模型，只改这一段的分块和它们在各空间的向量。实际是否可检索取「文档启用且段落启用」；文档启用时只打开段落启用的分块。
- 改正文或标题路径时，删掉这一段的所有分块（含关联问题）重新生成，关联问题也用新的标题路径重新向量化；新分块的 `position` 接在文档最大值后面。正文改了会让 `content_sha` 变化，引用这一段的评测用例随之失效。
- 新增段落追加在文档末尾，`enabled = true`，分块是否可检索跟随文档。
- 关联问题：NFC、去首尾空白，≤ 300 字，不含控制字符；按 `fold` 去重；每段最多 30 条。存为 `source_type = 1` 的分块，向量化文本是「标题路径 + 问题」。检索时关联问题分块命中归到所属段落，`matched_questions` 列出命中的问法。
- AI 生成：`temperature` 0.3、最多 512 个输出 token、要求 JSON 对象、关掉思考；段落正文包在 `<段落内容>` 标签里声明为数据，正文里的闭合标签先去掉。回包不是 JSON 时按行解析。`model_or_route` 在 schema 里可空，但为空时报 400 `MODEL_TARGET_REQUIRED`。
- 重建继承：只记停用的段落和有关联问题的段落，按旧版本段落的 `content_sha` 对到新段落。
- 审计动作：`knowledge.paragraph.create`、`update`、`enable`、`disable`、`delete`，`knowledge.paragraph.question.add`、`remove`。

### 5.4 多源导入

- CSV：编码探测沿用文本插件的 `decode_text`；分隔符在 `, ; \t |` 里嗅探，`.tsv` 固定制表符；每 50 行一个 Markdown 表格块，每块重复表头；单元格总数超过解析限制的 `max_chars` 时报 `TEXT_TOO_LONG`。
- FAQ：每条问答一个段落，正文是答案，标题路径是「分类 / 标准问题」（没有分类时只有标准问题）；标准问题和相似问法都存为关联问题分块。同时写出 Markdown 原文件、`blocks.json` 和 `content.md`，所以之后能重新分块。文件名不以 `.md` 结尾时补上。按生成的 Markdown 的 sha256 去重，`parse_report` 记 `faq_count`。
- 网页抓取（`deps.py` 的 `_SafeHttpWebFetcher`）：`SafeHttpClient` 不允许私网地址、走出网代理、超时 20 秒；大小上限取上传上限和 5 MiB 中较小的；只收 `text/html`、`application/xhtml+xml`、`text/plain`、`text/markdown`。
- 网页文档名：用户填了就用（没有扩展名时按类型补），否则取 `<title>`，再不行取 URL 路径最后一段。`source_url` 记跳转后的最终地址。按正文 sha256 去重。
- 网页刷新：抓取在加锁之前；内容没变时只更新 `updated_at`，不记审计；变了时覆盖同一个对象存储键，记 `knowledge.document.refresh_web`。failed 的文档即使内容没变也会重新解析。
- 审计动作：`knowledge.document.import_faq`、`import_web`、`refresh_web`。

### 5.5 混合检索进阶

- 邻段：一条 SQL 按（文档、版本、位置）取前后各 `neighbor_window` 段，只取启用的段落；和命中段落同一顶层标题（或任一方没有标题）才拼上。邻段不计入 token 预算，也不改命中段落的 `content_sha`。
- 查询改写：没开 `rewrite_query` 或没给 `query_model_or_route` 时直接用原问题。开了时把最近 4 轮对话和当前问题分别包在 `<历史对话>`、`<当前问题>` 里，`temperature` 0、最多 256 个输出 token、要求 JSON、关掉思考，最多取 3 条子查询。
- 改写成功时只用改写后的查询召回，原问题不再单独召回；第 2 条起的子查询路名加 `#2`、`#3`，所有路一起做 RRF；子查询依次召回，不并发。只有一条改写时用它重排，多条时用原问题重排。
- 降级：调用抛任何异常都退回原问题，`rewritten_queries` 为空；回包不是合法 JSON 时也用原问题，但 `rewritten_queries` 记为原问题。没有单独设超时，靠模型网关的超时。

### 5.6 评测飞轮与回流池

- 合成候选池：已就绪、已启用文档里启用的段落，按文档创建时间倒序、段内位置取前 300 段；优先用 ≥ 30 字的段落。按文档轮流抽样，并发 4 路，单段失败只跳过这一段；题目按 `fold` 去重。每道题 `temperature` 0.4、最多 256 个输出 token、要求 JSON。合成不入库，不记审计。
- 批量保存：和库里已有用例按 `fold` 比较，重复的跳过；加上已有用例超过 100 条时整批 `EVAL_CASES_LIMIT`；期望段落必须是正在提供检索的段落，否则 `EVAL_PARAGRAPH_INVALID`。成功时记一条 `knowledge.eval_case.batch_create`，摘要只有条数。
- 回流池：`query_norm = fold(query)`，`ON CONFLICT` 落在部分唯一索引 `uq_kb_missed_query_open` 上，open 时累加 `occurrences` 并覆盖 `query_text`、`hit_count`、`top_score`。`top_score` 由调用方给，命中测试页取第一条的重排分，没有时取 RRF 分。登记、改状态、删除前先确认知识库不在删除中，分别记 `knowledge.missed_query.record`、`update`、`delete` 审计，改状态只在状态真的变了时记。列表按 `last_seen_at` 倒序。

### 5.7 逆向诊断手术台（前端）

- 候选判定只看段落：候选所属段落在结果里就是保留，即使这个分块本身被过滤；重排分低于阈值是过滤；其余（没进 top_n、超出 token 预算、没参与重排）都算截断。
- 漏斗五级从输出往源头排：输出段落、重排与阈值、RRF 融合、双路召回与分词、源分块。点哪一级，候选列表就按哪一级筛：输出级只列保留的，源分块级只列关联问题分块，其余列全部。
- 「设为重排阈值并重跑」把阈值设成该候选重排分向下取两位，同时打开重排；「存为库默认参数」把本次的数值覆盖并进知识库的 `retrieval_defaults`，只在有数值覆盖时出现。
- 补同义词复用新增术语接口，提交 `主词 = 同义词` 一行，成功后重跑。
- 绑定问法弹窗：从命中卡片进来时目标段落已定；从面板进来时，用问题或关键词以不重排的命中测试找段落，单选。
- 待优化问题池跳转：`KbTabs.vue` 提供 `provideDiagnoseBridge`，点「逆向诊断」后切到命中测试页签并带入问题自动检索；详情页地址带 `?q=` 时，命中测试页签挂载后也会带入并检索。
- 网页导入按钮在知识库没开 `allow_external_parse` 时不可点；段落在线治理只在文档 ready 且有 `edit` 时出现。

## 6 遗留

下一轮见 knowledge-admin-v2.md。

- 给已有术语补同义词会静默失效：后端 `on_conflict_do_nothing` 直接返回空，前端仍提示已保存。
- 绑定问法的长度：前端 500 字，后端 300 字；v2 的几个弹窗没设长度上限。
- 段落启停、命中测试里改段落后，知识库读数不刷新。
- 手工改过、新增的段落，在重新分块或重新解析后会丢：重建时只按旧内容哈希继承启停和关联问题。
- `access_controlled` 过滤目前没有调用方传入当前用户，零命中自动进回流池（`source=runtime`）也没接入，都要等智能体运行时。
- 候选淘汰原因只分保留、过滤、截断三类，各路原始分不在执行详情里。
- 文档列表不能按标签、来源、是否过期筛选；FAQ 只能逐行填。
- 命中测试只要 `view` 权限，却能自选改写和重排模型，只读用户也能产生费用。
- `retrieval/service.py` 505 行已超上限，`sources_service.py` 500 行。（已处理：前者拆出 `retrieval/assemble.py`，后者拆成 `sources_common.py`、`sources_faq.py`、`sources_web.py`）
- 文案不合界面规范：诊断阶段名带编号、标题带括号说明、「逗号分隔」写进了文案。
