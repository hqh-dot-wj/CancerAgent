# 管理后台：知识库与模型中心页面 v1

后端接口见 [knowledge-v1.md](knowledge-v1.md) 第 11 节和 `docs/api/openapi.json`；前端约定见 `AGENTS.md`「前端约定」「界面规范」与 [iam-v1.md](iam-v1.md) 第 8.5 节（共享件清单）。

本文是这一轮实现的唯一依据。多个 agent 并行开发时，接口、文件归属、组件契约都以本文为准。

## 0 已定决策

| 问题 | 决定 |
| --- | --- |
| 范围 | 知识库页面做全：列表、新建、文档、命中测试、评测、术语、设置、换模型、授权。模型中心只做后端已有接口支持的：列表、新建、连通性测试；修改、停用、删除、换 Key 下一轮补（要先补后端接口） |
| 上传 | 浏览器直传对象存储：先算 sha256 → `POST …/documents/uploads` 拿预签名表单 → 用 XHR 把表单和文件 POST 到存储（要上传进度）→ `POST …/complete`。不经过 API 服务，所以 Nginx 的 1m 请求体上限不受影响 |
| sha256 | `crypto.subtle.digest('SHA-256', await file.arrayBuffer())`。文件上限 200 MiB，整份读进内存可以接受。`crypto.subtle` 只在安全上下文（HTTPS 或 localhost）可用，取不到时提示「当前地址不支持计算文件指纹，请用 HTTPS 访问」，不引入第三方哈希库 |
| 对外存储地址 | 后端加配置 `S3_PUBLIC_ENDPOINT_URL`（主控做）：预签名用它，为空时用 `S3_ENDPOINT_URL`。正式环境里存储多半在内网，浏览器要走对外地址。预签名的 GET、PUT 链接签名含主机名，所以预签名另用一个按对外地址建的客户端，不事后替换主机；存储桶的 CORS 要放行管理后台来源，见 `deploy/README.md` |
| 状态刷新 | 轮询：文档表本页里有 uploading、processing、deleting 的行时每 5 秒刷新本页；评测作业未结束时每 3 秒；迁移未结束时每 5 秒。页面隐藏（`document.visibilityState === 'hidden'`）时暂停，组件卸载时停止。共享件 `useInterval`（第 3 节）；游标列表的轮询用 `list.refresh()`（静默刷新：不闪加载遮罩，失败时保留现有数据，翻页中跳过），增删改之后才用 `reload()` |
| 选模型 | OCR、重排的「模型或路由」存的是模型 id 或 `@别名`。下拉里路由在前、模型在后，按类别过滤。没有 `model.read` 时下拉加载不到，只显示当前值的原文 |
| 进入页面 | 知识库列表只要求登录：后端按可见范围过滤，没有任何授权的人看到空列表。模型中心各页要 `model.read`，供应商页要 `model.manage`（供应商列表含凭据前缀，后端要求 manage） |
| 资源动作 | 知识库页面上的按钮按 `kb.my_actions` 判断：`view` 看内容（命中测试、文档、评测）、`edit` 改（上传、设置、术语、用例、运行评测、换模型）、`grant` 授权、`transfer` 转移、`delete` 删除。只有 `knowledge.manage_any` 的人能看到库、能授权和删除，但看不到内容：内容类页签不渲染 |

## 1 文件归属

`frontend/apps/admin/` 下。标「骨架」的由主控先写好再派活；其余文件每个只属于一个 agent，只改自己名下的。需要改别人的文件时不要动手，写进报告。

| 代号 | 文件 | 内容 |
| --- | --- | --- |
| 骨架（主控） | `src/router/routes.ts`、`router/menu.ts`、`router/routes.test.ts`、`src/api/knowledge.ts`、`api/knowledgeDocuments.ts`、`api/knowledgeRetrieval.ts`、`api/knowledgeSpaces.ts`、`api/modelHub.ts`、`src/components/model/`（`ModelTargetSelect`、`SpaceSelect`、`useModelCatalog`）、`src/composables/useInterval.ts`、`src/components/audit/catalog.ts` 与 `locales/audit/` 的知识库动作、`locales/knowledge/`（共用文案：状态、阶段、错误码）、`src/views/knowledge/tabs.ts`（页签契约）、各页签的占位组件 | 路由、接口封装、选模型组件、轮询、审计文案、页签契约 |
| FK1 知识库 | `src/views/knowledge/KnowledgeListView.vue`、`KnowledgeDetailView.vue`、`views/knowledge/bases/`、`views/knowledge/settings/`、`views/knowledge/terms/`、`locales/kbBases/` | 列表、新建、详情框架（页头、读数、页签、删除）、设置、术语、授权页签的接入 |
| FK2 文档 | `src/views/knowledge/documents/`、`locales/kbDocuments/` | 上传队列、文档表、文档详情抽屉、段落列表 |
| FK3 检索与评测 | `src/views/knowledge/retrieval/`、`views/knowledge/eval/`、`locales/kbRetrieval/` | 命中测试、执行详情、评测集、评测作业 |
| FK4 换模型 | `src/views/knowledge/spaces/`、`locales/kbSpaces/` | 迁移列表、发起、切换、回滚、退役、取消、重试 |
| FM 模型中心 | `src/views/models/`、`locales/models/` | 供应商、模型、向量空间、路由四页 |
| 后端（主控） | `backend/app/core/config.py`、`app/core/storage.py` 及其测试 | `S3_PUBLIC_ENDPOINT_URL` |

测试文件和被测文件放在一起（`*.test.ts`），归属同上。

### 1.1 文案

- 每组只改自己的 `locales/<目录>/zh-CN.yaml` 和 `en.yaml`，两份的键必须一致（`plugins/i18n.test.ts` 会查）。
- `plugins/i18n.test.ts` 要求领域目录只写两个顶层键：和目录同名的键，以及共用的 `errors`；同一个键只能在一个文件里出现。所以每组一个目录、一个顶层键：
  - 骨架 `locales/knowledge/`：`knowledge.*`（状态、阶段、解析模式、迁移与评测状态、页签名、文档失败原因、`notFound`），以及知识库接口错误码 `errors.<CODE>`；
  - 骨架 `locales/modelPicker/`：`modelPicker.*`（选模型下拉的分组名）；
  - FK1 `kbBases.*`，FK2 `kbDocuments.*`，FK3 `kbRetrieval.*`，FK4 `kbSpaces.*`；
  - FM `models.*`，以及模型中心接口错误码 `errors.<CODE>`（先查别的文件里有没有同名键）。
- 共用文案直接用，不要在自己的目录里再写一份：如状态词 `knowledge.status.ready`、错误码 `errors.DOCUMENT_DUPLICATE`。
- 菜单名已有：`menus.knowledge`、`menus.models`。模型中心四页的菜单名由骨架加在全局 `locales/zh-CN.yaml` 的 `menus` 下：`providers`、`modelList`、`embeddingSpaces`、`modelRoutes`。

## 2 路由与菜单（骨架）

| 路径 | 名称 | 组件 | 进入条件 | 菜单 |
| --- | --- | --- | --- | --- |
| `/knowledge` | `KnowledgeList` | `views/knowledge/KnowledgeListView.vue` | 登录 | 一级「知识库」 |
| `/knowledge/:kbId` | `KnowledgeDetail` | `views/knowledge/KnowledgeDetailView.vue` | 登录（无权时接口返回 404，页内显示「知识库不存在或无权访问」） | 不显示，高亮「知识库」 |
| `/models/providers` | `ModelProviders` | `views/models/ProvidersView.vue` | `model.manage` | 「模型中心 / 供应商」 |
| `/models/list` | `ModelList` | `views/models/ModelsView.vue` | `model.read` | 「模型中心 / 模型」 |
| `/models/spaces` | `EmbeddingSpaces` | `views/models/SpacesView.vue` | `model.read` | 「模型中心 / 向量空间」 |
| `/models/routes` | `ModelRoutes` | `views/models/RoutesView.vue` | `model.read` | 「模型中心 / 路由」 |

- 详情页的页签用查询参数 `?tab=documents|hit-test|eval|terms|settings|spaces|grants` 表示，能直接打开某个页签，刷新后停在原处；默认 `documents`。
- `routes.test.ts` 的 `LOGIN_ONLY` 加上两个知识库页面，注释写明原因：可见范围由后端按授权过滤。
- 详情页不进菜单：路由 `meta.hidden = true`，`meta.activeMenu = '/knowledge'`；菜单高亮按 `activeMenu` 取（骨架改 `useMenu` 的高亮逻辑）。

## 3 骨架提供的共享件

### 3.1 接口封装（`src/api/`）

照 `api/users.ts` 的写法：类型从 `components['schemas']` 取，列表经 `toCursorPage`，函数接收可选的 `signal`。路径常量 `KNOWLEDGE_PATH = '/admin/v1/knowledge-bases'`、`MODEL_HUB_PATH = '/admin/v1/model-hub'`。

- `knowledge.ts`：`listKnowledgeBases`、`getKnowledgeBase`、`createKnowledgeBase`、`updateKnowledgeBase`、`deleteKnowledgeBase`、`reindexKnowledgeBase`；`listTerms`、`addTerms`、`removeTerm`。
- `knowledgeDocuments.ts`：
  - `createUpload`、`completeUpload`、`listDocuments`、`getDocument`、`listParagraphs`、`retryDocument`、`reindexDocument`、`setDocumentEnabled`、`deleteDocument`；
  - `UPLOAD_EXTENSIONS`：与后端 `app/knowledge/file_types.py` 相同的扩展名表，注释写明要同步；
  - `uploadToStorage(ticket, file, { onProgress, signal })`：用 XHR 发 `multipart/form-data`，先放 `ticket.fields` 的每一项，最后放 `file`；`withCredentials = false`；2xx 算成功，其余抛 `StorageUploadError`（`status` 为 0 表示网络中断或跨域被拒）；
  - `fileSha256(file)`：小写十六进制；没有 `crypto.subtle` 时抛 `Sha256UnavailableError`；
  - `duplicateDocumentId(detail)`：从 409 `DOCUMENT_DUPLICATE` 的 detail（「已有文档 {id}」）里取出已有文档的 id。
- `knowledgeRetrieval.ts`：
  - `hitTest`、`listEvalCases`、`createEvalCase`、`updateEvalCase`、`deleteEvalCase`、`submitEvalRun`、`listEvalRuns`、`getEvalRun`；
  - 常量 `EVAL_CASES_MAX`（100）、`EVAL_CASE_PARAGRAPHS_MAX`（20）、`QUERY_MAX_LENGTH`（500）、`ACTIVE_EVAL_RUN_STATUSES`。
- `knowledgeSpaces.ts`：
  - `listMigrations`、`getMigration`、`startMigration`、`switchMigration(kbId, id, forceReason?)`、`rollbackMigration`、`retireMigration`、`cancelMigration`、`retryMigration`；
  - 状态集合与后端一致：`FINISHED_MIGRATION_STATUSES`（retired、canceled，其余都占着知识库）、`RUNNING_MIGRATION_STATUSES`（要轮询）、`RETIRABLE_MIGRATION_STATUSES`、`CANCELABLE_MIGRATION_STATUSES`；理由长度 `FORCE_REASON_MIN_LENGTH`、`FORCE_REASON_MAX_LENGTH`。
- `modelHub.ts`：`listPresets`、`listProviders`、`createProvider`、`addCredential`、`addEndpoint`、`listModels`、`createModel`、`testModel`、`listEmbeddingSpaces`、`createEmbeddingSpace`、`listRoutes`、`createRoute`。这几个列表接口返回数组，不分页。

### 3.2 选模型（`src/components/model/`）

- `provideModelCatalog()` / `useModelCatalog()`：一次加载模型、路由、向量空间三份列表。页面（列表页、详情页）调一次 `provideModelCatalog()`，子组件用 `useModelCatalog()` 共用；没有提供者时自己加载。没有 `model.read` 时不请求，`available = false`。新建了模型、路由、空间后调 `catalog.reload()`。
- `<ModelTargetSelect v-model="value" category="rerank" :placeholder="…" />`：
  - 值是 `string | null`：模型 id 或 `@别名`，null 表示不指定（用配置的默认值）；
  - 选项分组：路由（`@别名`）在前，模型（显示名 · 模型名）在后，只列 `category` 相同且状态为 enabled 的；
  - 当前值不在选项里（被删、没权限）时照样显示原文。
- `<SpaceSelect v-model="spaceId" :exclude="[kb.space_id]" />`：值是空间 id，选项显示「名称 · 维度 · 类型」。
- `catalog.spaceLabel(id)`、`catalog.targetLabel(target)`：表格里把 id 换成名称，查不到时显示 `#id` 或原文。

### 3.3 其他

- `composables/useInterval(fn, ms, { active })`：`active` 为真且页面可见时每 `ms` 调一次 `fn`；上一次还没完成时跳过本次；页面重新可见时立即补一次；卸载时停止。
- `components/audit/catalog.ts`：加类别 `knowledge` 和全部动作（knowledge-v1.md 第 12 节），文案进 `locales/audit/`。
- `views/knowledge/tabs.ts`：页签契约，见第 4.2 节；另有 `kbAllows(kb, action)`：按 `my_actions` 判断，知识库删除中时只放行 view、use。各页签判断按钮用它，不要自己读 `my_actions`。
- `@agent-platform/api-client` 的 `request()`：成功响应没有响应体时返回 `undefined`（删除接口返回空的 202）。

## 4 知识库页面

界面规范照 `AGENTS.md`，这里只写这些页面特有的。

### 4.1 列表（FK1）

- 页头：标题「知识库」；右侧「新建知识库」，要 `knowledge.create` 且 `model.read`（要选向量空间）。
- 筛选：一个搜索框，占位「名称」，防抖用 `useDebounced`。
- 表格（`CursorTable`）：
  - 名称：链接到详情页，下面一行显示描述（单行省略）；
  - 文档、分块：数值；
  - 向量空间：`spaceLabel`，有迁移目标时加一个短标签「换模型中」；
  - 状态：只在删除中时显示「删除中」（warning）；
  - 更新时间。
- 空态：「暂无知识库」，有新建权限时附「新建知识库」按钮。
- 新建弹窗：
  - 字段：名称、描述、向量空间（`SpaceSelect`）、解析模式（单选：自动、仅本地、全部 OCR）、允许外发解析（开关）、OCR 模型（`ModelTargetSelect category="ocr_doc"`）、重排模型（`category="rerank"`）。分块策略、检索参数留到设置页。
  - 开关旁就近写后果：「开启后，扫描页会发给所选的 OCR 服务」。
  - 名称按 `nameIssue` 校验。
  - 成功后跳到详情页。

### 4.2 详情（FK1 写框架，各页签由对应的组写）

- 页头：标题为知识库名称；右侧「删除」，要 `delete`。用 `ConfirmAction`，确认框写明：「删除后文档、分块和向量都会清除，不能恢复」。
- 页头下一行读数：文档 N、分块 N、向量空间（名称）。删除中时整页只读，顶部显示「删除中」标签。
- 页签与可见条件：
  - 文档：`view`
  - 命中测试：`view`
  - 评测：`view`
  - 术语：`view`
  - 设置：`edit`
  - 换模型：`view`
  - 授权：`grant`（`ResourceGrantPanel`）
  - 一个页签都看不到时（只有 manage_any）：显示授权页签和删除按钮。
- **页签契约**（`views/knowledge/tabs.ts`）：
  - 每个页签组件的 props 是 `{ kb: KnowledgeBaseOut }`；
  - 改了知识库本身（统计、空间、设置）时 emit `changed`，详情页据此重新拉 `getKnowledgeBase`；
  - 页签只在第一次打开时挂载，切走不卸载（`ElTabs` 的懒加载）；轮询要在页签隐藏时停：详情页通过 `provide` 给出当前页签名，页签用 `useTabActive(name)` 取。
- 骨架先放好各页签的占位组件，名字固定：
  - `documents/DocumentsTab.vue`
  - `retrieval/HitTestTab.vue`
  - `eval/EvalTab.vue`
  - `terms/TermsTab.vue`
  - `settings/SettingsTab.vue`
  - `spaces/SpacesTab.vue`

### 4.3 文档（FK2）

- **工具栏**：
  - 左侧筛选：状态下拉（占位「状态」）、搜索框（占位「文件名」）；
  - 右侧「上传」按钮，要 `edit`：点开文件选择，可多选，`accept` 取 `UPLOAD_EXTENSIONS`。
  - 也支持把文件拖进表格区域。
- **上传队列**：工具栏下方的一个列表，只在有任务时出现。
  - 每个文件一行：文件名、进度条、状态。状态依次是：计算指纹 → 上传中（百分比）→ 已提交；失败时显示原因，附「重试」。
  - 同时最多传 2 个。
  - 409 `DOCUMENT_DUPLICATE` 显示「已存在」，附「查看」，打开已有文档的详情抽屉（id 用 `duplicateDocumentId` 取）。
  - 400 的 `UNSUPPORTED_FILE_TYPE`、`FILE_TOO_LARGE` 照错误码文案显示。
  - 全部完成 3 秒后队列收起；已提交的行出现在表格里。
  - 关闭或刷新页面时，如果还有没传完的，浏览器原生提示离开（`beforeunload`）。
- **表格**：
  - 名称；
  - 状态：
    - 已就绪 success；
    - 处理中 primary，后面接阶段短词：解析、OCR、图片识别、分块、向量化；
    - 失败 danger，悬停显示错误码文案和 `error_detail`；
    - 上传中、删除中 info；
    - 有告警（`DocumentOut.warnings` 非空）时状态后面接一个告警图标，悬停或聚焦时逐条列出翻译后的告警（`DocumentWarnings.vue`），不加文字；
  - 启用：开关，要 `edit`，只有 ready 的行可切换；
  - 页数、大小（KB / MB）、更新时间。
- **行操作**，按状态出现：
  - 重试：failed；
  - 重建：ready，下拉两项「重新分块」「重新解析」；知识库开了图片理解时，重新解析的确认框换一句：图片会再发给视觉模型，模型没换时已识别的沿用原描述、不再计费；
  - 删除：要 `edit`，用 `ConfirmAction`。
- **刷新**：本页有 uploading、processing、deleting 的行时轮询（第 0 节）。有文档进入终态时 emit `changed`，让读数更新。
- **详情抽屉**：点行打开。
  - 基本信息：sha256 前 12 位、上传人、版本。
  - 解析报告（`parse_report`）：只展示总页数、本地页数、OCR 页数、OCR 模型与花费、图片统计、图片识别模型与花费、警告列表；没有就不显示这一块。每行最后一格占满剩下的列（`reportItems.ts`），免得 ElDescriptions 把下一格压窄塞进上一行。
    - 图片：只在有 `figures` 且 `found > 0` 时出现一行，如「14 处 · 待识别 3 · 已过滤 10 · 未取到 1（占位图 1）」，为 0 的部分不显示，只有「未取到」展开原因。跑过图片识别（有 `described`）时「待识别」换成「已识别 / 识别失败 / 未识别」，装饰图并进「已过滤」；
    - 模型与花费：OCR 看 `ocr_model`、`ocr_cost_cny`，图片识别看 `figures.model`、`figures.cost_cny`；只在有模型或花费不为 0 时出现，金额最多 6 位小数，单位「元」。图片识别有模型、花费为 0 表示这一轮全部沿用了旧描述。不显示 tokens；
    - 警告：已知告警码（`figures_not_described`、`figures_unreadable`、`figures_failed`、`figures_rejected`、`ocr_skipped_pages`、`ocr_rejected`）翻成文案，其余原样显示。跳过的页后面跟一条原因，如「OCR 不可用：未配置 OCR 模型」。
  - 段落列表：游标分页，每段显示标题路径、页码、正文（超过 6 行折叠）。

v2 扩展见 [knowledge-v2.md](knowledge-v2.md) 第 2.1、2.2、5.3、5.4 节。

### 4.4 命中测试（FK3）

- **输入区**：
  - 问题输入框（多行，最多 500 字），回车执行，Shift+回车换行；
  - 「参数」折叠面板，字段对应 `RetrievalOptions`：返回条数、是否重排、重排模型（`ModelTargetSelect`）、向量和关键词权重、RRF k、候选数、重排候选数、重排阈值、最大向量距离。用 `ElInputNumber` 的 min、max、step 表达范围；为空时用知识库默认值，占位文字显示默认值。
- **结果列表**：每条一张卡片。
  - 标题路径（用 / 连接）、文档名和页码；
  - 正文：超过 6 行折叠；
  - 分数：RRF、重排、距离，没有的不显示。
  - 有 `edit` 时，每张卡片左侧可以勾选，选中后出现「加入评测集」：用当前问题和勾选的段落新建用例。
- **执行详情**：折叠面板，默认收起。
  - 分词结果：标签；
  - 各路：表格，列为路、空间、候选数、取向量耗时、SQL 耗时、错误；
  - 重排：模型、耗时、是否降级；
  - 总耗时。
- 空结果：「没有命中」。`QUERY_EMPTY` 在前端拦掉：问题为空时按钮不可点。

v2 扩展见 [knowledge-v2.md](knowledge-v2.md) 第 2.4、5.7 节。

### 4.5 评测（FK3）

- **上半部分：评测作业**
  - 最近一次作业的读数：Recall@5、MRR、向量路 Recall@5、已评测 / 用例数、时间。没有成功的作业时显示「暂无评测结果」。
  - 「运行评测」按钮：要 `edit`，有未结束的作业时不可点并显示进行中的状态。
  - 提交后轮询（第 0 节）。失败时显示错误码文案：`EVAL_CASES_EMPTY` 显示「用例都已失效」。
  - 历史表格：时间、状态、Recall@5、MRR、提交人。点行打开抽屉，逐条列用例结果：问题（按 case_id 对到用例）、Recall@5、首个命中名次、错误标签。
- **下半部分：评测集**
  - 表格：问题、期望段落数、失效数（大于 0 时 warning 标签）、更新时间；行操作编辑、删除。
  - 「新建用例」弹窗：问题，加上「找段落」区域。
    - 用问题跑一次命中测试，列出结果供勾选；也可以换个关键词再搜。
    - 已选段落以标签列出，可以移除。
    - 最多 20 个。
  - 用例上限 100 条：到上限时「新建用例」不可点，旁边显示「已达上限」。

v2 扩展见 [knowledge-v2.md](knowledge-v2.md) 第 2.4、5.6 节。

### 4.6 术语（FK1）

- 「添加术语」：多行输入，一行一个，或用逗号、顿号分隔；去重、去空后提交，一次最多 200 个。提交后显示「新增 N 个」，已有的跳过。
- 表格：术语、添加人、时间；行操作删除。

v2 扩展见 [knowledge-v2.md](knowledge-v2.md) 第 2.3、5.2 节。

### 4.7 设置（FK1）

- 只有 `edit` 能看到这个页签。表单分三组，组标题按需加：
  - **基本**：名称、描述、访问控制开关；
  - **解析**：解析模式、允许外发解析（就近写后果）、OCR 模型；
  - **检索**：重排模型、`RetrievalDefaults` 的各项、`ChunkPolicy` 的各项。
- 数值都用 `ElInputNumber` 的 min、max 表达范围，取值同 OpenAPI。
- 「保存」只提交改过的字段（PATCH）。
- 改了分块策略后，保存按钮旁出现「全部重建」，先确认再调 `reindexKnowledgeBase(reparse=false)`；确认框写明「会重新分块和向量化所有文档，期间检索结果可能变化」。

### 4.8 换模型（FK4）

- **顶部读数**：当前空间（名称）；有保留期空间时显示「上一个空间 名称 · 保留至 时间」。
- **「换向量模型」按钮**：要 `edit` 和 `model.read`（要选目标空间），有未结束的迁移时不可点。
  - 弹窗字段：目标空间（`SpaceSelect`，排除当前空间）、「校验通过后自动切换」开关。
  - 确认框写明会产生的费用：「会把全部分块用新模型重新向量化，产生模型调用费用」。
- **迁移表格**：发起时间、从 → 到（空间名）、状态、进度、评测、操作。
  - 进度：`done_chunks / total_chunks` 进度条，第几轮补扫；
  - 评测：新旧两组指标，取自 `eval_report.metrics`，达标 success、不达标 danger；
  - 状态短词：准备中、回填中、校验中、可切换、已切换、已回滚、失败、已退役、已取消。
- **操作**按状态出现，规则同后端状态机 `app/knowledge/spaces/state.py`：
  - 切换：可切换时。
    - 评测不达标时要填理由（5 到 500 字），确认框列出新旧指标。
    - 后端返回 409 `EVAL_FORCE_REASON_REQUIRED` 时，同样弹出填理由的框。
  - 回滚：已切换时。
  - 退役：已切换、已回滚时。确认框写明「旧空间的向量会被删除，之后不能再回滚」。
  - 重试：失败时。
  - 取消：未结束且还没切换时。
- **刷新**：未结束时轮询。状态变化时 emit `changed`，因为知识库的空间字段会跟着变。

### 4.9 授权（FK1 接入）

`<ResourceGrantPanel resource-type="knowledge_base" :resource-id="kb.id" />`，转移所有者也在面板里。

## 5 模型中心页面（FM）

都是单表格页：页头只有标题，主操作在右侧。新建按钮和行操作要 `model.manage`，没有时不渲染。列表接口返回数组，前端分页不做，表格直接全量显示。管理接口与确认框见 [model-hub-v2.md](model-hub-v2.md) 第 6、7 节。

共用的做法（`views/models/shared/`）：

- 编辑弹窗复用新建的字段组件（`ProviderFields`、`ModelBasicFields` 等带 `editing` 属性），不能改的字段禁用展示；只提交改过的字段（`patch.ts` 的 `changedFields`：打开时和现在的表单各整理成一份完整请求体再比，可空字段清空时传 `null`）。
- 停用、删除走 `ActionConfirmDialog`：先拉引用，再写说明、列出引用；删除时有引用就不给确认按钮；确认后被 409 `MODEL_HUB_RESOURCE_IN_USE` 拒绝时重新拉引用。启用直接执行、不确认。
- 引用列表 `ReferenceList`：每行「类别 名称 字段」，按类别、名称排；说明里的计数「2 个知识库、1 条路由」同一个引用方只算一个。

### 5.1 供应商（`model.manage`）

- 表格：名称、预设、托管类型、驻留、凭据（每把一个状态标签：正常、冷却中、额度用尽、无效、已停用）、状态；行操作：编辑、停用 / 启用、删除。
- 新建弹窗：
  - 先选预设（`listPresets`），选中后带出默认的地址、鉴权方式、协议、驻留，都可以改；
  - 名称；
  - 初始凭据：
    - 一般预设是一个 API Key 密码框；
    - 鉴权方式为 `baidu_aip` 时换成 API Key 和 Secret Key 两个密码框，前端拼成 JSON `{"api_key": …, "secret_key": …}` 再提交；
  - 「高级」折叠：自定义地址、代理、限流（rpm、burst）。限流留空时后端用预设的默认限流，占位显示它（`default_rate_limits`）。
- 编辑弹窗：预设、托管类型、鉴权方式只读；凭据不在这里改。
  - 请求头回显名称（`custom_header_names`），值不回显，占位用圆点表示已有值。
  - 请求头整组替换：没动过不提交；动过就每行都要填值；全删掉时传 `null` 清空（自定义请求头鉴权不能清空）。
- 停用写明「名下 N 个模型都将不能调用。」；删除时名下有模型就不给删，没有时写明一并删除的凭据和节点数。
- 详情抽屉：
  - 凭据表：标签、前缀、优先级、权重、状态、冷却至、连续失败、最近错误（失败计数为 0 时两列都是「—」）；「添加凭据」弹窗。
    - 行操作：编辑（标签、优先级、权重）、测试（下拉选这个供应商的模型，只用这把凭据）、换 Key、停用 / 启用、删除。
    - 「启用」同时负责恢复：凭据不是「正常」时（含无效、额度用尽、冷却中）按钮是「启用」，直接执行；正常时是「停用」，要确认。
    - 停用、删除这把凭据时，如果它是唯一正常的凭据，追加「供应商下的模型都将调用失败。」
  - 节点表：只有自建供应商才有；名称、地址、并发上限、权重、状态（检查失败的错误悬停在状态上）、延迟、检查时间；「添加节点」弹窗；行操作：编辑、检查、停用 / 启用、删除。
  - 凭据只显示前缀，后端也只返回前缀。
  - 抽屉从模型目录（`provideModelCatalog`，由供应商页提供）取这个供应商的模型，给凭据测试用。

### 5.2 模型（`model.read`）

- 筛选：类别下拉（占位「类别」）、供应商下拉（占位「供应商」）。
- 表格：显示名、模型名、类别、供应商、近 7 天调用、近 7 天费用（元）、状态。
  - 供应商名先取供应商列表（`model.manage`），没有时取 `ModelOut.provider_name`，都没有才显示 id。
  - 近 7 天两列：`groups?group_by=model&since=<7 天前>&limit=200` 一次请求，按 `model_id` 合并（`useModelUsage7d.ts`）。没出现的模型：`others` 为空时是 0，不为空时显示「—」；加载失败也显示「—」，不弹提示。
  - 行操作（`model.manage`）：测试连通（结果用消息提示：成功时显示耗时，失败时显示 detail）、编辑、停用 / 启用、删除。
- 新建弹窗：
  - 供应商、类别；
  - 「从推荐中选」：列出所选供应商对应预设的 `recommended_models`，选中后带出模型名、显示名、能力、上下文长度；
  - 模型名、显示名；
  - 「高级」折叠：最大上下文、最大输出、超时、计费单价、`api_options`（JSON 文本框，提交前校验能否解析）。
- 编辑弹窗：供应商、类别、模型名只读，不列推荐；单价折叠里就近写「只影响之后的调用」；升级模型的候选去掉它自己；被空间引用的模型改维度（409 `MODEL_HUB_FIELD_LOCKED`）时提示挂在默认参数下。
- 详情抽屉：只读内容之上是近 7 天读数和本页会话里最近一次测试结果（不落库）；有 `model.manage` 时最后列出引用。

### 5.3 向量空间（`model.read`）

- 表格：id、名称、模型、维度、类型（vector / halfvec）、模型版本；行操作「引用」（`model.manage`）打开引用列表。空间不能改，这一轮也不能删。
- 新建弹窗：名称、向量模型（只列 embedding 类别）、维度、类型、模型版本。维度可留空，占位「自动探测」：不提交 `dims`，后端调一次模型、按实际返回的维度建；超出类型上限时 400 `MODEL_SPACE_DIMS_UNSUPPORTED`。
  - 确认框写明：「创建后不能修改；换模型要新建空间再迁移」。

### 5.4 路由（`model.read`）

- 表格：别名、类别、主模型、经济模型、备用模型（按顺序，用 → 连接）、驻留上限、描述、状态；行操作（`model.manage`）：测试、编辑、停用 / 启用、删除。
  - 测试走完整规划，结果用消息提示「实际使用 <模型>，耗时 N ms」。
- 新建弹窗：
  - 别名：前缀 `@` 固定显示在输入框前面，只能填小写字母、数字和 `._/-`；
  - 其余项在 `RouteFields`（新建、编辑共用）：类别；驻留上限；主模型；经济模型；备用模型（逐个添加，可拖动排序）；描述。
  - 主模型、经济模型、备用模型都按所选类别过滤。
- 编辑弹窗：别名、类别只读；路由现在用着、已停用的模型也列出来，才能显示名称。打开时拉一次引用，换了主模型又有知识库在用时，在主模型下面写「N 个知识库会改用新模型。」

## 6 工程约束（所有前端 agent）

- **共享件优先**：先找 `components/common`、`composables`、`components/model`、`@agent-platform/shared`，没有再写。
- **权限**：先用 `useCan` 或 `<Can>` 判断再请求。没有权限的页签、按钮不渲染，不是置灰。
- **代码形状**：钩子会对改过的 `.ts`、`.vue` 跑 ESLint。
  - 文件 ≤ 400 行，函数 ≤ 60 行，语句 ≤ 30 条；
  - 参数 ≤ 4，嵌套 ≤ 4，复杂度 ≤ 10，回调嵌套 ≤ 3；
  - 数字只能是 -1、0、1、2，其余提成具名常量；
  - 不加 `eslint-disable`、`@ts-ignore`，不改 ESLint 配置和抑制文件；
  - 样式跑 `pnpm exec stylelint <文件>`，属性按 recess-order 排。
- **测试**（在 `frontend/` 下跑 `pnpm exec vitest run <测试文件>`）：
  - 组件测试用 `src/testing` 的 `mount`、`signIn`、`flush`、`findByText`、`probeTableColumns`；
  - 等待用 `vi.waitFor`，不写固定时长的等待；
  - 接口用 `vi.mock('@/api/…')` 替换。
  - 每个页面至少覆盖：权限分支（有、无动作时按钮和页签出不出现）、主流程、错误码文案、表格列（`probeTableColumns`）。
  - 有轮询的组件用假定时器，测：开始轮询、停止轮询、隐藏时暂停。
- **只跑自己相关的检查**：
  - `pnpm exec vitest run <自己的测试文件>`；
  - `pnpm exec eslint <自己的文件>`；
  - `pnpm exec prettier --check <自己的文件>`；
  - `pnpm --filter @agent-platform/admin typecheck`；
  - 不跑全量。
- **其他**：
  - 不做 git 操作，不启动或停止服务；
  - 用 Python 写文件时用 `newline="\n"`；
  - 汇报时列出跑过的测试文件、每项检查各跑了几次，以及需要改别人文件的地方。

## 7 验收

1. 一个有 `knowledge.create` 和 `model.read` 的普通用户，能新建知识库、上传 txt、docx、PDF 文件，看到它们从处理中变成已就绪，再做命中测试，并看到执行详情。
2. 只有 `view` 的人看不到上传、设置、换模型按钮；只有 `knowledge.manage_any` 的人只看到授权页签和删除按钮。
3. 评测：把命中测试的结果加入评测集，运行评测，看到作业从进行中变成已完成，并显示 Recall@5 和 MRR。
4. 换模型：发起迁移后进度条前进，状态到「可切换」后可以切换、回滚、退役。
5. 模型中心：用百度预设建供应商（AK/SK 两个框），添加 PaddleOCR-VL 模型并测试连通；建向量空间和 `@ocr` 路由，再在知识库设置里选到它们。
6. 前端全量（`check-frontend`）通过，后端相关测试通过。

## 8 实现记录

各组在设计没写细的地方做的决定，以及主控合并时的改动。

### 8.1 主控合并时的改动

- `useCursorList` 加 `refresh()`：静默刷新本页，不切换 `loading`，失败时保留数据、不记错误，正在翻页或筛选时跳过。文档、换模型两个页签的轮询都改用它。
- 上传重试：表单过期、或超过提交宽限期（409 `DOCUMENT_STATE_CONFLICT`）后重新登记前，先删掉自己上次登记、还停在「上传中」的那行，否则后端按重复拒绝；已被巡检清掉时忽略 404。文件已传上去、只是提交失败时，不重新登记，只再提交一次。
- 「重新解析」先确认：可能再次调用外部 OCR、产生费用。「重新分块」只在本地算，不确认。

### 8.2 各组的取舍

- 知识库（FK1）：
  - 新建时显式提交「允许外发解析」，默认关，所以后端配置 `KNOWLEDGE_DEFAULT_ALLOW_EXTERNAL_PARSE` 在界面上不起作用。
  - OCR 模型只在开关打开时出现。
  - OCR、重排、视觉模型不选时用平台默认。选择框的占位：平台配了写「默认」，没配写「未配置」（`GET model-defaults`，全应用查一次，没查到时照旧写「默认」）。新建弹窗、设置页、命中测试的参数面板都这样（2026-12-22）。
  - 「全部重建」在含分块策略的保存成功之后才出现。
  - 设置表单关掉浏览器原生校验：分块次序（chunk_min < chunk_max ≤ paragraph_max）用随其他项变化的 min、max 表达，提交前再检查一次。
- 文档（FK2）：
  - 重试也不会成功的失败（重复、类型不支持、过大、库在删除、空文件、没有 `crypto.subtle`）只给「移除」。
  - 页签卸载后，正在传的继续传完，等待中的不再启动。
- 命中测试与评测（FK3）：
  - 评测集为空时「运行评测」不可点。
  - 读数取作业列表里最近一次成功的作业。
  - 页面上有两组表格，所以两部分各有标题。
- 换模型（FK4）：
  - 发起要 `edit` 和 `model.read`。
  - 切换、回滚也加了确认框。
  - 退役的确认框写出实际要删除的空间：回滚后再退役，删的是新空间。
- 模型中心（FM）：
  - 路由的主模型、备用模型只列模型，不列路由，因为后端只收模型 id。
  - 鉴权方式为 `none` 时不显示凭据框。
  - OAuth2 凭据仍是一个框，粘贴 JSON。
  - 模型页的供应商名先取供应商列表（有 `model.manage` 时），否则取 `ModelOut.provider_name`，没有 `model.manage` 也能看到名称。
  - 字段拆成可复用组件（MH-F1）：表单用 v-model 传整个对象，子组件用 `useFieldModels` 拆字段。父组件自己改表单时也要经 `updateModel`，否则同一轮里子组件接着改会把它盖掉（新建路由的别名就踩过）。
  - 行操作的按钮都平铺，不收进「更多」：凭据五个，表格横向滚动，操作列固定在右侧。凭据「测试」是下拉，选本供应商的模型；没有模型时不出现。
  - 换 Key 不另弹确认框：「保存后立即改用新 Key。」写在换 Key 弹窗里、保存按钮上方。
  - 改路由的影响面只在换了主模型时出现，没换主模型时不提示。
  - 确认框的标题带名称（「停用「千问 Plus」」），说明只写后果；没有引用时停用写「停用后不能再调用。」，删除写「删除后不能恢复。」
- 文案：vue-i18n 会把 `@` 当成链接语法，「Recall@5」要写成 `Recall{'@'}5`。

### 8.3 遗留

- `*_by` 字段（上传人、提交人、添加人）只有用户 id：本人显示「我」，其他人显示 id。要显示姓名，后端得补名称字段或批量查询接口。（排在 knowledge-admin-v2.md 第二步：IAM 按 id 批量查名）
- ~~向量空间的维度不探测~~：已做，不填维度时创建时探测（model-hub-v2.md 第 6.7 节）。
- 删除中的知识库，授权页签仍可操作：`ResourceGrantPanel` 没有只读属性，靠后端拒绝。（排在 knowledge-admin-v2.md 第二步）
- ~~模型中心的修改、停用、删除、换 Key~~：已做，见 model-hub-v2.md 第 6、7 节。
