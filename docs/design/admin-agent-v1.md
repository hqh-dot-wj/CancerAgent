# 管理后台：智能体页面 v1 设计

| 项 | 内容 |
| --- | --- |
| 范围 | M2.1、M2.2 的后台智能体页面：列表、新建、设置、授权、简单模式表单、画布、调试面板、版本；M2.3、M2.4 里属于后台页面的部分：工具、HTTP 请求、人工输入和容器、聚合、子流程节点的配置面板，错误策略的配置，调试面板里的确认卡片和人工输入表单。工具管理页面（注册 MCP 服务等）见 toolhub-v1.md |
| 关联 | [智能体与工作流后端](agent-v1.md) 第 2–9 节（共享约定），第 12、17、18.4、19、21 节；[架构设计](../architecture.md) 第 7.3、9.3、9.4、10.6–10.9 节，ADR-17、ADR-18；[知识库页面](admin-knowledge-v1.md)；[身份认证与权限](iam-v1.md) 第 6 节、第 8.5 节；[工具中心与 MCP](toolhub-v1.md) |
| 日期 | 2026-12-22 |
| 状态 | 已定稿，M2.1 实现中 |

本文是后台智能体页面实现的唯一依据。字段名、出口、事件、接口、问题码和错误码以 agent-v1.md 第 2–9 节为准，本文不重复定义；本文发现的约定问题列在第 13.2 节，由 agent-v1.md 的维护者决定改不改。前端约定和界面规范见 `AGENTS.md`。

## 0 已定决策

| 问题 | 决定 |
| --- | --- |
| 编辑的数据 | 表单和画布都改同一份草稿图（agent-v1.md 2.1）。编辑器在内存里持有这张图，表单、画布、配置面板都只经编辑器提供的操作改它 |
| 表单还是画布 | 按服务端返回的 `shape`：`simple` 时编排页签显示「表单 / 画布」切换，默认表单；`custom` 时只有画布，不出现切换 |
| 画布 | `@xyflow/vue` 2.1.0（ADR-17，2026-12-22 核对，MIT，peer `vue ^3.5.27`，依赖 `@vueuse/core ^14.3.0`）。只在后台用，代码放在 `apps/admin/src/workflow/`，不另起共享包 |
| 画布的状态 | 草稿图是唯一的数据源。Vue Flow 用受控模式（单向 `:nodes`、`:edges`），拖动、删除、连线都由 `@nodes-change`、`@edges-change`、`@connect` 翻译成对草稿图的操作，再由草稿图推导出 Vue Flow 的节点和连线 |
| 前端校验 | 只做两件即时的事：连线时的合法性检查，和模板里引用的着色。其余一律以服务端返回的 `issues` 为准（agent-v1.md 第 4 节），不在前端再写一套校验 |
| 变量选择器 | 前端按图在本地推导「这个位置能用哪些变量」。规则和后端共用一组样例（第 11.4 节），两边的测试都跑这组样例 |
| 模板编辑器 | CodeMirror 6。占位符 `{{#节点 id.输出名#}}` 显示成整块的标签，删除时整块删除；输入 `{{` 或点插入按钮弹出变量选择器。存的就是原文，不做任何求值 |
| 保存 | 自动保存：最后一次修改后 1.5 秒保存，连续修改时最长 10 秒保存一次；每次 `PUT …/draft` 带 `If-Match`。412 时弹冲突对话框（第 3.2 节） |
| 响应头与问题列表 | `api-client` 的 `request()` 只返回响应体，解析错误时只留固定的几个字段，`issues` 会丢；它的复杂度登记在 `eslint-suppressions.json`，不能改。另加 `packages/api-client/src/meta.ts`：`requestWithMeta()` 返回响应体和 `ETag`，失败时抛出的错误保留 problem 的扩展成员，`problemIssues(error)` 取出 `issues`。草稿、发布、回滚、调试运行的封装用它 |
| 撤销重做 | 编辑器自己记历史（最多 50 步），不依赖 Vue Flow。画布结构和配置面板的修改都能撤销；快捷键只在画布获得焦点时生效，输入框里用浏览器自带的撤销 |
| 事件流 | `@agent-platform/chat-ui` 的 `sse/`：用 fetch 读流，自己解析 SSE，支持 `Last-Event-ID` 续传、心跳超时重连和主动关闭。不用 EventSource：它读不到非 200 响应的状态码和 problem+json，401、404 时只会无限重连，也不能中途换成带 `last_event_id` 的请求 |
| 事件归并 | `chat-ui` 的 `run/`：纯函数把事件归并成运行状态（状态、回答、引用、待处理项、节点状态、用量）。后台现在用，前台 M5 复用 |
| chat-ui 的范围 | M2 里只放 TS（SSE、事件归并、Markdown 渲染），不放 `.vue` 组件：`packages` 的测试项目没有 Vue 插件，前台也不用 Element Plus。确认卡片、人工输入表单在后台用 Element Plus 写，前台 M5 另写 |
| Markdown | 回答、人工输入的 `content` 都按不可信内容处理：`chat-ui` 的 `MarkdownContent`（`renderMarkdownVNodes()`）。markdown-it 15（`html: false`、关掉图片）只做解析，token 直接拼成 VNode，文字都是文本节点，属性只放白名单；不用 v-html、innerHTML |
| 布局 | 新节点按放下的位置或「接在某出口后面」自动摆放；工具栏的「整理」用 `@dagrejs/dagre` 3.x（MIT）从左到右排。位置存进草稿的 `layout`，可撤销 |
| 容器 | 迭代、循环用 Vue Flow 的父子节点（`parentId`、`extent: 'parent'`）。v1 只能在容器里新建节点，已有节点不能拖进拖出容器 |
| 节点 id | 新建时按前缀加序号生成（`llm_1`），之后不能改；显示名用 `title` |
| 权限 | 按 `GET /agents/{id}` 返回的 `my_actions` 判断，先判断再请求；没有的页签和按钮不渲染 |

## 1 路由、菜单与页面

### 1.1 路由（骨架）

| 路径 | 名称 | 组件 | 进入条件 | 菜单 |
| --- | --- | --- | --- | --- |
| `/agents` | `AgentList` | `views/agents/AgentListView.vue` | 登录 | 一级「智能体」，图标 `MagicStick` |
| `/agents/:agentId` | `AgentDetail` | `views/agents/AgentDetailView.vue` | 登录（无权时接口 404，页内显示「智能体不存在或无权访问」） | 不显示，`meta.activeMenu = '/agents'` |

- 列表只要求登录，可见范围由后端按授权过滤；`routes.test.ts` 的 `LOGIN_ONLY` 加上这两个页面，注释写明原因。
- 详情页的页签用 `?tab=build|versions|grants|settings`，默认 `build`，照知识库的 `useTabQuery` 写一份。
- 菜单放在「知识库」之后。全局文案里已有 `menus.agents: 智能体管理`，改成「智能体」，和页头标题一致（待确认 13.1 第 2 条）。
- 编排页签要占满内容区：路由加 `meta.fullHeight`，`AdminLayout` 看到它时去掉主区的内边距和滚动，由页面自己管理高度（骨架改 `AdminLayout.vue`）。

### 1.2 页面清单

| 页面或页签 | 进入条件 | 内容 | 里程碑 |
| --- | --- | --- | --- |
| 列表 | 登录 | 搜索、类型筛选、表格、新建 | M2.1 |
| 详情页头 | `view` | 标题、读数、发布、删除 | M2.1 |
| 编排 | `view` | 表单或画布、问题、保存状态；有 `edit` 时右侧是调试面板 | 表单 M2.1，画布 M2.2 |
| 版本 | `view` | 版本表、回滚、覆盖草稿、查看；对比在 M2.2 | M2.1 |
| 授权 | `grant` | `ResourceGrantPanel` | M2.1 |
| 设置 | `edit` | 名称、描述 | M2.1 |

不在本期：API Key（M5，`api_key` 动作）、线上运行日志（M5，`logs` 动作）。

### 1.3 详情页的组织

```text
页头：智能体名称                                   [发布] [删除]
读数：对话型 · 当前版本 v3 · 发布于 12-22 10:00   [有未发布的修改]
页签：编排 | 版本 | 授权 | 设置
───────────────────────────────────────────────────────────────
编排页签：
工具栏：[表单|画布]  已保存  ↶ ↷  问题 3  整理                 [调试]
┌─────────────────────────────────────┬───────────┬────────────┐
│ 表单，或 画布（节点库在左侧）          │ 节点配置    │ 调试面板    │
│                                     │ （选中时）  │ （打开时）  │
└─────────────────────────────────────┴───────────┴────────────┘
```

- 读数一行写类型、当前版本和发布时间；没发布过时写「未发布」（info）。草稿和当前版本不一致时，末尾加 warning 标签「有未发布的修改」。
- 节点配置面板宽 400px（M2.2 实现时从 360px 放宽，见第 16 节），调试面板宽 400px，都在编排区右侧。窗口宽度小于 1440px 时两者只开一个，打开一个就收起另一个。
- 编排区最小宽度 1280px；更窄时整页横向滚动，不做移动端。

### 1.4 权限

`views/agents/tabs.ts` 提供 `agentAllows(agent, action)`，各处按它判断，不直接读 `my_actions`。

| 动作 | 能做什么 |
| --- | --- |
| `view` | 进详情、看草稿（表单和画布只读）、看版本 |
| `edit` | 改草稿、调试运行、用历史版本覆盖草稿、改设置、管理工具绑定（M2.3） |
| `publish` | 发布、回滚 |
| `grant` | 授权页签 |
| `delete` | 删除 |
| `transfer` | 在授权面板里转移所有者 |

- 只有 `view` 时：编排页签只读，没有调试面板，工具栏没有保存状态和撤销。
- 只有 `agent.manage_any`、没有 `view` 时：只显示授权页签和删除按钮，和知识库一致。
- 新建要 `agent.create`。模型、知识库、工具的下拉都带 `action=use`，只列自己能用的；带 `action=use` 时这些列表只要求登录（agent-v1.md 第 8 节、18.4）。

## 2 列表与新建

### 2.1 列表

- 页头：标题「智能体」；右侧「新建智能体」，要 `agent.create`。
- 筛选：搜索框（占位「名称」，`useDebounced`）；类型下拉（占位「类型」，选项「对话型」「任务型」）。
- 表格（`CursorTable`）：
  - 名称：链接到详情页，下面一行显示描述（单行省略）；
  - 类型：对话型、任务型，纯文字；
  - 版本：取 `current_version`，已发布写「v3」，`has_unpublished_changes` 为真时后面接 warning 标签「有修改」；没发布过只显示 info 标签「未发布」；
  - 所有者：`useUserNames` 取姓名；
  - 更新时间。
- 空态：「暂无智能体」，有新建权限时附「新建智能体」按钮。

### 2.2 新建

弹窗字段：

| 字段 | 控件 | 规则 |
| --- | --- | --- |
| 名称 | 输入框 | 1–50 字符，按 `nameIssue` 校验 |
| 类型 | 单选按钮「对话型」「任务型」，默认对话型 | 旁边就近写「创建后不能修改」 |
| 描述 | 多行输入 | 可空，最多 500 字符 |

- 请求带 `Idempotency-Key`（弹窗打开时生成一次，重复点击用同一个）。
- 成功后跳到详情页的编排页签。草稿是 agent-v1.md 2.9 的默认简单模式，所以先看到表单。

## 3 编排页签

### 3.1 工具栏

| 项 | 出现条件 | 说明 |
| --- | --- | --- |
| 「表单 / 画布」切换 | `shape = simple`（M2.2 起；M2.1 只有表单） | 切换前先把待保存的修改存掉，切换按存后的 `shape` |
| 保存状态 | 有 `edit` | 短词：「保存中」「已保存」「保存失败」，失败时附「重试」 |
| 撤销、重做 | 画布模式且有 `edit` | 图标按钮，悬停显示快捷键 |
| 问题 | 有 `issues` 时 | 「问题 3」，有 `error` 级时红色、只有 `warning` 时黄色；点开是问题列表（第 4.6 节） |
| 整理 | 画布模式且有 `edit` | 自动布局 |
| 流程设置 | 画布模式 | 会话变量和运行上限，在右侧配置区打开（第 4.4 节） |
| 调试 | 有 `edit` | 打开或收起调试面板 |

### 3.2 草稿编辑器（`workflow/editor/`）

`useDraftEditor(agentId)` 在详情页创建，经 `provide` 给编排页签、版本页签和调试面板共用。它管：

| 状态或操作 | 说明 |
| --- | --- |
| `graph` | 当前草稿图，`shallowRef`，每次修改换一个新对象（不可变更新），未变的节点沿用旧对象 |
| `revision`、`etag` | 最近一次读到或保存成功的值 |
| `shape`、`issues` | 最近一次服务端返回的值 |
| `dirty`、`saving`、`saveError` | 有未保存的修改、正在保存、上次保存失败 |
| `apply(op)` | 唯一的修改入口：执行一个操作（第 4.2 节的操作清单），进历史，安排自动保存 |
| `flush()` | 立即保存并等它结束；调试、发布、切换模式、离开页面前调用 |
| `undo()`、`redo()` | 第 4.7 节 |
| `reload()` | 丢掉本地修改，重新拉草稿，清空历史 |

加载：`GET /agents/{id}/draft` 得到 `{graph, revision, shape, issues}`，`etag` 从响应头取（`requestWithMeta()`，第 0 节）。

自动保存：

- 修改后 1.5 秒保存；连续修改时最长 10 秒一定保存一次。
- 同一时间只有一个保存请求；请求期间又有修改，等它回来再存最新的。
- 保存成功后更新 `revision`、`etag`、`shape`、`issues`，不覆盖本地的 `graph`。如果请求发出后本地再没改过，就用响应里的 `graph` 替换本地的，保证和服务端一字不差。
- 失败（网络、5xx）：状态显示「保存失败」和「重试」；之后再有修改时自动再试。
- 页面隐藏（`visibilitychange`）、离开路由前先 `flush()`。还有没存上的修改时，离开路由弹确认框，关闭或刷新页面用浏览器原生提示（`beforeunload`）。

冲突（412 `ETAG_MISMATCH`）：别人或另一个标签页先保存了。弹窗内容：

- 标题「草稿已被修改」；正文写谁、什么时候改的（`draft_updated_by` 是 `UserBrief`，直接用其中的姓名，`draft_updated_at`；见第 13.2 节第 3 条）。
- 弹窗不能直接关掉（没有关闭按钮，ESC、点遮罩都不关）：不选的话自动保存会一直停着。
- 「载入最新」（主按钮）：`reload()`，本地修改丢弃。
- 「仍然保存」（danger）：重新读一次 `etag`，用本地的图覆盖。按钮上方就近写后果：「对方的修改会被覆盖」。

400 `DSL_VERSION_UNSUPPORTED`、`AGENT_KIND_MISMATCH` 不会在正常操作里出现，按错误码文案提示，编辑器转成只读。
保存遇到 404 `AGENT_NOT_FOUND`（智能体刚被删）：编辑器标记为已删除并转只读，不再保存，离开时直接放行。换到另一个智能体（`/agents/a` 到 `/agents/b`，路由不变）时在 `onBeforeRouteUpdate` 里先保存，只改查询参数不触发；组件卸载时还有没存的修改照样发出去，不等结果。

### 3.3 简单模式表单（`views/agents/build/SimpleForm.vue`）

表单只改简单形状里的字段，改不出别的形状。分组标题按需加（一页里有多组同类字段）。

| 分组 | 表单字段 | DSL 字段（节点 id 固定） | 控件与规则 |
| --- | --- | --- | --- |
| 模型 | 模型 | `agent.config.model.model_or_route` | `ModelField`：`ModelTargetSelect category="llm"`，只列有 `use` 的；绑了工具（M2.3）时加 `capability="tool_call"` |
| | 温度 | `agent.config.model.params.temperature` | `ElInputNumber` 0–2，步长 0.1，可清空 |
| | Top P | `agent.config.model.params.top_p` | 0–1，步长 0.05，可清空 |
| | 推理强度 | `agent.config.model.params.reasoning_effort` | 下拉「低」「中」「高」，可清空；只在所选模型有 `reasoning` 能力时出现 |
| | 备用模型 | `agent.config.fallback_models` | 多选，最多 3 个（`multiple-limit`），选项同模型 |
| 提示词 | 系统提示词 | `agent.config.system_prompt` | `TemplateEditor`，变量只列 `sys.*`，最多 20000 字符 |
| | 用户消息 | `agent.config.query` | `TemplateEditor`，变量列开始节点的输入、`sys.*`、会话变量。对话型放在「高级」里（默认 `{{#start.query#}}`，很少改），任务型放在这里 |
| 知识库 | 知识库 | `agent.config.knowledge.kb_ids` | `KnowledgeBaseSelect` 多选，只列有 `use` 的，最多 10 个。清空时把 `knowledge` 整个置为 `null` |
| | 没检索到时 | `agent.config.knowledge.no_hit_policy.mode` | 单选「固定回复」「模型直接回答」 |
| | 固定回复 | `agent.config.knowledge.no_hit_policy.text` | 多行输入；只在「固定回复」时出现 |
| | 检索参数 | `agent.config.knowledge.options` | 折叠面板，`RetrievalOptionsFields`（第 4.5 节）；为空的项用各知识库自己的默认值 |
| | 检索查询 | `agent.config.knowledge.query` | 「高级」里，`TemplateEditor`，可空（空时用用户消息） |
| 工具（M2.3） | 工具 | `agent.config.tool_binding_ids` | 第 4.4 节「工具绑定」 |
| 输入字段 | 输入字段 | `start.config.inputs` | `FieldDeclEditor`，类型限 string、number、boolean、array[string]，最多 20 个，名字不能是 `query`、`files` |
| 对话 | 带上最近几轮 | `agent.config.history_turns` | `ElInputNumber` 0–20；只有对话型出现 |
| 高级 | 最大步数、最多工具调用、最大输出 token | `agent.config.limits.*` | `LimitsFields`，默认 8、10、2000，上限待定（第 13.2 节第 15 条）；工具调用次数在 M2.3 才出现 |
| | 整次运行：最多执行节点次数、最长时间（秒）、最多 token | 图上的 `limits.*` | `RunLimitsFields`，可清空，空时用平台默认值；最大值是平台默认值的 2 倍（agent-v1.md 第 20 节），取法见第 13.2 节第 15 条 |

- 「高级」是默认收起的折叠面板，标题就叫「高级」。
- 回复节点（`answer`）、结束节点（`end`）在简单形状里是固定的，表单不显示。
- 字段下的错误来自 `issues`：按 `node_id` 和 `path` 对到字段（第 4.6 节）。
- 只有 `view` 时整张表单 `disabled`。

## 4 画布（M2.2 起）

### 4.1 目录与依赖

| 目录 | 内容 |
| --- | --- |
| `workflow/dsl/` | 纯 TS：类型别名（`types.ts`，从 `components['schemas']` 取）、图的不可变操作、作用域推导、模板解析、条件运算符表、id 生成。不依赖 Vue |
| `workflow/editor/` | 草稿编辑器、历史、问题索引 |
| `workflow/controls/` | 配置面板共用的控件：变量选择器、模板编辑器、条件编辑器、取值输入、字段声明、模型、知识库、检索参数、上限、错误策略 |
| `workflow/nodes/` | 节点注册表 `registry.ts` 和每种节点一个目录：`index.ts`（登记项）、`*Card.vue`（画布卡片的内容）、`*Panel.vue`（配置面板） |
| `workflow/canvas/` | 画布：`WorkflowCanvas.vue`、DSL 与 Vue Flow 的映射、连线检查、节点外框、节点库、问题列表、布局、快捷键 |

新增依赖（骨架加）：

| 包 | 版本 | 协议 | 用在哪 | 批次 |
| --- | --- | --- | --- | --- |
| `@xyflow/vue` | 2.1.x | MIT | 画布 | M2.2 |
| `@dagrejs/dagre` | 3.1.x | MIT | 整理布局 | M2.2 |
| `@codemirror/state`、`@codemirror/view`、`@codemirror/autocomplete`、`@codemirror/commands` | 6.x | MIT | 模板编辑器 | M2.1 |
| `markdown-it`、`@types/markdown-it` | 15.x、14.x | MIT | `chat-ui` 的 Markdown 渲染 | M2.1 |

- `@xyflow/vue` 自带 `@vueuse/core` 14，和 Element Plus 带的 15 并存。我们自己的代码不直接 import `@vueuse/core`。
- 样式：画布组件里 `import '@xyflow/vue/style.css'`，只进画布的异步分包。它的样式包在 `xyflow` 层里，`styles/tailwind.css` 开头要先声明层序 `@layer theme, base, xyflow, components, utilities;`（骨架改）。
- 暗色：`<VueFlow :force-color-mode>` 绑定 `useAppStore().dark`。
- 画布、节点、CodeMirror 都只在详情页的异步分包里，不进首屏。

### 4.2 DSL 与 Vue Flow 的映射（`canvas/mapping.ts`）

草稿图推导 Vue Flow 的数据，不反向同步：

| DSL | Vue Flow |
| --- | --- |
| 节点 `id`、`type` | `node.id`、`node.type`（类型名直接当 Vue Flow 的节点类型） |
| `layout[id].x/y` | `node.position`；容器内的节点相对容器，和 Vue Flow 的父子坐标一致 |
| `layout[id].width/height` | 容器节点的 `width`、`height` |
| `parent_id` | `node.parentId`，加 `extent: 'parent'`；数组里容器排在自己的子节点前面 |
| — | `node.data = { nodeId }`：卡片按 id 从编辑器取配置，不经 Vue Flow 传大对象 |
| 连线 | `edge.id = ${source}:${source_handle}->${target}`，`sourceHandle = source_handle`，`targetHandle = 'in'` |
| 开始节点 | `deletable: false` |

Vue Flow 的变更翻译成编辑器操作：

| Vue Flow | 编辑器操作 |
| --- | --- |
| `position` 变更（拖动结束时） | `moveNodes`：一次拖动只进一条历史 |
| `remove`（Delete 键、右键删除） | `removeNodes`、`removeEdges`；删节点时一并删相连的线 |
| `select` | 不进草稿，只改界面上的选中状态 |
| `dimensions` | 忽略（尺寸由内容决定；容器的尺寸只认 `NodeResizer` 的结果） |
| `@connect` | 通过第 4.6 节的检查后 `addEdge` |

编辑器的操作清单（`dsl/graph.ts`，全是纯函数，返回新图）：`addNode`、`removeNodes`、`moveNodes`、`updateNodeConfig`、`renameNode`（只改 `title`）、`addEdge`、`removeEdges`、`duplicateNode`、`setLayout`（整理布局）、`setConversationVariables`、`setErrorPolicy`、`resizeContainer`。

- 不能在原对象上改：`@xyflow/vue` 2.x 不再响应就地修改（迁移指南的「Immutability」一节）。
- 卡片里的出口数随配置变化（条件、类别、按钮）时，调用 `updateNodeInternals(id)`。
- 出口隐藏要用 `visibility: hidden`，不能 `display: none`，否则 Vue Flow 量不到尺寸。

### 4.3 节点注册表（`workflow/nodes/registry.ts`）

每种节点在注册表里登记一项，加一种节点不用改画布核心：

```ts
interface NodeSpec<T extends NodeType> {
  type: T;
  milestone: 'M2.1' | 'M2.2' | 'M2.3' | 'M2.4' | 'M3';  // 当前版本没开放的不进节点库
  icon: Component;                                 // @element-plus/icons-vue
  idPrefix: string;                                // 新建时的 id 前缀
  kinds: readonly AgentKind[];                     // 能用在哪种类型里
  singleton?: boolean;                             // 开始、结束：只能有一个
  container?: boolean;                             // 迭代、循环
  allowInContainer: boolean;
  supportsErrorPolicy: boolean;
  defaultConfig(ctx: NodeContext): NodeConfigOf<T>;
  outlets(config: NodeConfigOf<T>): OutletSpec[];  // 出口：id 和显示名
  outputs(config: NodeConfigOf<T>, ctx: NodeContext): OutputDecl[];  // 输出名和类型；结束节点的类型为 null，和后端 NODE_SPECS 一致
  card: Component;                                 // 卡片正文
  panel: Component;                                // 配置面板
}
```

- `NodeType`、`NodeConfigOf<T>` 从生成的类型里取（`workflow/dsl/types.ts`），不手写字段。
- `NodeContext` 给出画布类型（`chat` 或 `task`），以及外部数据的缓存：工具操作的输入输出结构（M2.3）、子流程的输入输出（M2.4）。
- 文案键统一：类型名 `agentNodes.types.<type>`，悬停说明 `agentNodes.hints.<type>`，出口名 `agentNodes.outlets.<id>`。

| 节点 | 图标 | id 前缀 | 类型 | 出口 | 输出（`outputs()` 怎么算） | 前端里程碑 |
| --- | --- | --- | --- | --- | --- | --- |
| 开始 `start` | `VideoPlay` | 固定 `start` | 都可 | `out` | 对话型：`query`、`files` 加 `inputs`；任务型：`inputs`。`files` 在 M5 之前不进变量选择器 | M2.1 |
| 智能体 `agent` | `MagicStick` | `agent` | 都可 | `out` | `text`、`citations` | M2.1 |
| 大模型 `llm` | `ChatLineSquare` | `llm` | 都可 | `out` | `text`；`response_format.kind = json` 时加每个字段 | M2.2 |
| 知识检索 `knowledge_retrieval` | `Search` | `kb` | 都可 | `out` | `result` | M2.2 |
| 条件分支 `if_else` | `Share` | `if` | 都可 | 各 `case.id`、`else` | 无 | M2.2 |
| 问题分类 `question_classifier` | `Guide` | `cls` | 都可 | 各类别 `id` | `class_id`、`class_name` | M2.2 |
| 参数提取 `parameter_extractor` | `Filter` | `ext` | 都可 | `out` | 每个参数，加 `missing` | M2.2 |
| 模板 `template` | `Tickets` | `tpl` | 都可 | `out` | `output` | M2.2 |
| 变量赋值 `variable_assigner` | `EditPen` | `var` | 对话型 | `out` | 无 | M2.2 |
| 回复 `answer` | `ChatDotRound` | `answer` | 对话型 | `out` | 无 | M2.1 |
| 结束 `end` | `Finished` | 固定 `end` | 任务型 | 无 | 无 | M2.1 |
| 工具 `tool` | `Tools` | `tool` | 都可 | `out` | `text`、`json`，加操作输出结构的顶层字段 | M2.3 |
| 人工输入 `human_input` | `User` | `human` | 都可 | 各按钮 `id`、`timeout` | 每个字段，加 `action` | M2.3 |
| HTTP 请求 `http_request` | `Link` | `http` | 都可 | `out` | `status_code`、`headers`、`body`、`json` | M2.3 |
| 迭代 `iteration` | `List` | `iter` | 都可 | `body`、`out` | `output`；容器内另有 `item`、`index` | M2.4 |
| 循环 `loop` | `RefreshRight` | `loop` | 都可 | `body`、`out` | 各循环变量，加 `iterations`；容器内另有 `index` 和循环变量 | M2.4 |
| 聚合 `aggregator` | `Connection` | `agg` | 都可 | `out` | 每组一个 | M2.4 |
| 子流程 `subflow` | `Files` | `sub` | 都可 | `out` | 任务型目标：它结束节点的 `outputs`；对话型目标：`text` | M2.4 |
| 代码 `code` | `Cpu` | `code` | 都可 | `out` | 声明的 `outputs` 里名字不为空的那些（executor-v1.md 9.1） | M3 |

- 后端从 M2.1 起就支持前 11 种（agent-v1.md 第 1 节），前端到有画布的 M2.2 才放进节点库。注册表的模块常量 `CURRENT_MILESTONE` 决定节点库列到哪个里程碑。
- M2.1 没有画布，但开始、智能体、回复、结束四项也在 M2.1 登记：简单表单、只读查看、问题列表都靠注册表取类型名和输出。
- 选了「失败分支」的节点，出口多一个 `error`；`error` 这一侧的下游另外能用 `error_code`、`error_message`（第 4.10 节）。
- id 的序号取图里同前缀的最大序号加 1，删掉的不复用，免得引用指向新节点。
- `code` 在 M3 登记，配置面板和步骤详情见 executor-v1.md 第 11 节；`skill` 在 M4 登记，见 store-v1.md 12.3、12.4。草稿里出现没登记的类型时（以后的版本建的），画布显示一个只读的「暂不支持的节点」卡片。

节点库（画布左侧）按组排：基础（智能体、大模型、知识检索、回复、结束），逻辑（条件分支、问题分类、迭代、循环、聚合），转换（参数提取、模板、变量赋值、代码），外部（工具、HTTP 请求、人工输入、子流程）。

- 组之间用组名区分。
- 每项只写类型名，悬停显示一句用途（`agentNodes.hints.*`），见第 9 节的例外说明。
- 按当前类型（对话型、任务型）和里程碑过滤；已有的开始、结束不再出现。
- 拖到画布上放下，或点一下加到视野中央。

### 4.4 节点卡片与配置面板

**卡片**（`canvas/NodeFrame.vue` 是外框，正文来自注册表的 `card`）：

- 外框：类型图标、`title`（没有时用类型名）、右上角的运行状态（第 5.3 节）、问题标记（有问题时一个红点或黄点，悬停列出问题文案）。
- 入口在左边，出口在右边；多出口的节点（条件分支、问题分类、人工输入）一行一个出口，出口名写在行里。
- 每个出口旁有一个「+」：点开节点类型菜单，新建的节点接在这个出口后面，放在右侧。
- 正文只放摘要，没配的项不显示，不写「请选择模型」之类的提示：

| 节点 | 卡片正文 |
| --- | --- |
| 开始 | 输入字段名（对话型先列「用户问题」） |
| 智能体 | 模型名；知识库数、工具数（短标签） |
| 大模型 | 模型名；结构化输出时一个「JSON」标签 |
| 知识检索 | 前两个知识库名，多的写「等 N 个」 |
| 条件分支、问题分类 | 每个条件或类别一行 |
| 参数提取 | 参数名 |
| 模板、回复 | 正文第一行，超长省略；占位符显示成标签 |
| 变量赋值 | 被写的会话变量名 |
| 结束 | 输出名 |
| 工具 | 工具名 / 操作名 |
| 人工输入 | 标题；每个按钮一行，最后一行「超时」 |
| HTTP 请求 | 方法和主机 |
| 聚合 | 组名 |
| 子流程 | 目标智能体名 |

**配置面板**（`canvas/Inspector.vue` 承载，正文来自注册表的 `panel`）：

- 面板头：图标、可编辑的 `title`（最多 50 字符）、节点 id（灰色小字，可复制，模板里引用的就是它）。
- 面板正文按节点类型，字段一一对应 agent-v1.md 第 3 节，范围全部用控件的 min、max 和选项表达：

| 节点 | 面板字段（控件） |
| --- | --- |
| 开始 | 输入字段（`FieldDeclEditor`，类型限 string、number、boolean、array[string]，名字不能是 `query`、`files`） |
| 智能体 | 同第 3.3 节的表单，外加「资料」（`context`，`VariablePicker` 只列 `array[object]`，即上游知识检索的 `result`） |
| 大模型 | 模型、备用模型、系统提示词、用户消息、资料、带上最近几轮（对话型）、输出格式（单选「文本」「JSON」，JSON 时出现 `FieldDeclEditor`，类型限 string、number、boolean、array[string]、array[number]、object，最多 20 个，名字不能是 `text`）、最大输出 token |
| 知识检索 | 查询（`TemplateEditor`）、知识库（1–10 个）、检索参数 |
| 条件分支 | 条件列表：每个条件一个 `ConditionEditor`，可上下移动、删除，最多 10 个；最后固定一行「否则」 |
| 问题分类 | 模型、查询、类别（名称、描述，2–20 个，可拖动排序）、补充说明（`TemplateEditor`，只列 `sys.*`）、带上最近几轮 |
| 参数提取 | 模型、查询、参数（`FieldDeclEditor`，1–20 个，类型限 string、number、boolean、array[string]、array[number]）、补充说明（只列 `sys.*`） |
| 模板 | 模板（`TemplateEditor`，多行） |
| 变量赋值 | 每行：会话变量（下拉）、操作（「设为」「追加」「清空」，追加只对数组出现）、值（`ValueOrRefInput`），1–20 行 |
| 回复 | 回复内容（`TemplateEditor`，多行） |
| 结束 | 每行：输出名、取值（`VariablePicker`），1–20 行 |
| 工具（M2.3） | 绑定（这个智能体的绑定）、操作、参数（按操作的 `input_schema` 顶层属性逐个生成 `ValueOrRefInput`，必填的标星）、超时（不超过操作声明的上限） |
| 人工输入（M2.3） | 标题、内容（`TemplateEditor`）、表单字段（`FieldDeclEditor`，0–20 个，类型限 string、number、boolean、array[string]，默认值可以是变量）、按钮（名称、样式，1–5 个）、等待时长（分钟，1–10080） |
| HTTP 请求（M2.3） | 方法（GET、POST、PUT、PATCH、DELETE）、地址（`TemplateEditor`，协议、主机、端口里出现占位符时就地标红）、查询参数和请求头（名称加 `TemplateEditor`，各最多 20 行）、请求体（单选「无」「JSON」「表单」「文本」：表单是「名称加 `TemplateEditor`」的行，最多 20 行；JSON 和文本是 `TemplateEditor`）、认证（「无」或选这个智能体的 HTTP 凭据，见下文「HTTP 凭据」）；地址失焦或换凭据时调 `POST /agents/{id}/http-targets/check`，就地提示白名单和凭据的源对不对得上、超时（1000–60000 毫秒） |
| 迭代（M2.4） | 列表（`VariablePicker` 只列数组）、并行数（1–10）、收集哪个输出（只列容器内节点的输出）、某项出错时（「终止」「跳过」「记为空」） |
| 循环（M2.4） | 最多几轮（1–100）、循环变量（名字、类型、初值）、结束条件（`ConditionEditor`）、每轮后更新（循环变量 ← 容器内节点的输出） |
| 聚合（M2.4） | 1–10 组，每组：名字、方式（「取第一个有值的」「全部收集」）、变量（2–10 个，必须同类型，第一个选定后只列同类型的） |
| 子流程（M2.4） | 目标智能体（只列有 `use`、已发布的）、输入（目标是任务型时按它开始节点的输入逐个生成 `ValueOrRefInput`，对话型时只有「用户问题」） |

- 支持错误策略的节点，面板最后多一组「出错时」（第 4.10 节）。

**流程设置**（工具栏「流程设置」，M2.2）：整张图的设置，在配置区打开，和节点面板互斥。

- 会话变量（只有对话型）：名字、类型、默认值（只能是常量），最多 20 个。简单形状不能有会话变量，加了以后草稿变成自定义形状，编排页只剩画布。
- 运行上限：同第 3.3 节「整次运行」一行。
- 只有 `view` 时面板全部 `disabled`。

**工具绑定**（M2.3，智能体节点和表单里的「工具」）：

- 列出这个智能体的绑定（`GET /agents/{id}/tool-bindings`），每行：工具名、启用的操作数、是否需要确认、勾选框。勾上的绑定进 `tool_binding_ids`，最多 10 个。
- 「添加工具」弹窗：
  - 先选工具（`GET /tools?action=use`）；
  - 再勾选启用的操作（`GET /tools/{tool_id}/operations`），有外部副作用的操作后面接 warning 标签「有副作用」；
  - 别名：可选，是函数名的前缀，保存后不能改；
  - 「需要确认」开关只管没有副作用的操作，不锁定；有副作用的操作一律要确认，在操作行上标「需确认」（toolhub-v1.md 9.2）；
  - 工具设成每个绑定自带凭据时，按工具的认证方式填凭据（toolhub-v1.md 9.2 的 `config_override`），用密码框，保存后只显示脱敏提示。
- 绑定的修改、删除在同一个列表里；删除时线上版本还在用会返回 409 `TOOL_BINDING_IN_USE`，按错误码文案提示。
- 工具状态为停用、已吊销的，行上显示状态标签，勾选框不可用。
- 操作的 `available` 为假（待复核、被停用、已从服务上消失）时，在操作行上标出状态。

**HTTP 凭据**（M2.3，HTTP 请求节点的「认证」）：

- 下拉列这个智能体的凭据（`GET /agents/{id}/http-credentials`），末尾是「管理凭据」。
- 「管理凭据」弹窗：列表（名称、类型、目标源、提示、更新时间）；新建要填名称、类型、请求头名（类型是自定义请求头时）、目标源和密钥；可以更换密钥、改名称和目标源；删除时线上版本还在用会返回 409 `CREDENTIAL_IN_USE`，按错误码文案提示。
- 密钥只写不读，保存后只显示脱敏提示。

### 4.5 通用控件（`workflow/controls/`）

**变量选择器 `VariablePicker`**

- 输入：当前节点 id、允许的类型（一个或一组）、是否只要可信变量（系统提示词和「补充说明」只给 `sys.*`）。
- 候选按来源分组：系统、会话（对话型）、开始、上游各节点（按图上的先后），容器内另有「当前项」一组。每项显示节点 `title` / 输出名和类型标签。
- 候选由 `dsl/scope.ts` 的 `availableRefs(graph, nodeId, specs)` 推导：
  - 主图里当前节点的所有上游节点的输出（经任意连线可达），加系统变量、开始节点输出和会话变量；
  - 容器内的节点：容器内的上游节点，加容器之前的全部候选，加容器变量；容器外的节点看不到容器内的节点，只能用容器的输出；
  - 失败分支的 `error_code`、`error_message`：从 `error` 出口走得到的下游都能用，经其他出口也走得到的（汇合点）也算，没走失败分支时读到 null，和汇合点引用某条分支上节点的输出一样（与 agent-v1 第 13.2 节一致）；
  - 按类型过滤，完全相等才算匹配（模板例外：模板里能用除文件以外的所有类型）。
- 这些规则和后端的发布校验（`REF_NOT_UPSTREAM`、`REF_TYPE_MISMATCH`、`REF_UNTRUSTED`）必须一致，靠第 11.4 节的共用样例保证。
- 没有候选时显示「暂无可用变量」。

**模板编辑器 `TemplateEditor`**

- CodeMirror 6，单行和多行两种（单行时回车不换行）。
- 占位符用 `MatchDecorator` 加原子范围：按 agent-v1.md 2.6 的正则匹配 `{{#节点 id.输出名#}}`，显示成标签「节点名 / 输出名」，光标和删除把它当一个字符。正则写在 `dsl/template.ts`，和后端共用样例。
- 引用找不到节点或输出、或者不在候选里时，标签显示成红色；悬停显示原文。
- 插入：右下角一个 `{x}` 图标按钮，或者输入 `{{` 时弹出 `VariablePicker`，选中后插入占位符。
- 不做任何求值，也没有预览；值就是原文字符串。
- 长度上限交给 CodeMirror 的事务过滤（超过 20000 字符的输入不接受），不写「最多 20000 字」。

**条件编辑器 `ConditionEditor`**

- 每行：左边 `VariablePicker`；运算符下拉，只列左边类型能用的（`dsl/conditions.ts` 的表，同 agent-v1.md 2.7）；右边按左边的类型给输入框、数字框、开关或多值输入，旁边一个切换按钮把右边换成变量。`empty`、`not_empty`、`is_true`、`is_false` 没有右边。
- 多行时，行首是「且 / 或」切换，整组一个值。1–10 行。
- 运算符的文案：等于、不等于、包含、不包含、开头是、结尾是、属于、不属于、为空、不为空、大于、大于等于、小于、小于等于、为真、为假。

**取值输入 `ValueOrRefInput`**：常量输入（按类型）和变量之间切换，对应 `ValueOrRef`。

**字段声明 `FieldDeclEditor`**：表格式的行编辑，列为名字、显示名、类型、必填、默认值、可选值（只对 string）、最大长度（只对 string）。名字按 `^[a-z][a-z0-9_]{0,63}$` 用输入掩码限制，重名就地标红。类型下拉只列调用方允许的类型。

**其他**：

- `ModelField`：模型选择加 `params`（温度、Top P、推理强度）。
- `KnowledgeBaseSelect`：远程搜索的多选，带 `action=use`，只列能用的库（agent-v1.md 18.4）。
- 草稿里已选的模型或知识库，自己没有使用权时（比如别的编辑者选的）不在列表里：照样保留，显示它的 ID，控件标红，问题列表里对应 `MODEL_NOT_USABLE` 或 `KB_NOT_USABLE`。
- `RetrievalOptionsFields`：复用 `views/knowledge/retrieval/retrievalOptions.ts` 的 `PARAM_SPECS`（只导入，不改那个文件）。智能体可以绑多个库，没有统一的默认值，占位文字写「默认」。
- `LimitsFields`：最大步数、最多工具调用、最大输出 token。
- `RunLimitsFields`：图上的 `limits`，整次运行的上限。
- `ErrorPolicyFields`：第 4.10 节。

### 4.6 连线检查与问题定位

**连线时的即时检查**（M2.1 先实现在 `dsl/connect.ts`，M2.2 的 `canvas/connect.ts` 从这里转出，给 `<VueFlow :is-valid-connection>` 用）：

| 拒绝的连线 | 对应的问题码 |
| --- | --- |
| 连到自己；会形成环（在现有的图上从目标节点往下找，能找到源节点） | `CYCLE` |
| 跨容器边界：源和目标的 `parent_id` 不同。唯一的例外是容器的 `body` 出口连向自己内部的节点 | `CONTAINER_EDGE_CROSSING` |
| 重复：同一组 `(source, source_handle, target)` 已经有了 | `EDGE_DUPLICATE` |

- 开始节点的卡片不画入口，结束节点不画出口，连不上，不用再查。
- `connect.ts` 导出 `connectionIssue(graph, connection)`，返回上表的问题码或 `null`；共用样例的测试用它（第 11.4 节）。
- 不合法时，Vue Flow 把出口标成不可连（`valid` 类不出现），不弹提示。
- 其余问题（悬空的线、到不了回复或结束、引用不在上游……）都等保存后由服务端的 `issues` 报。

**问题列表**（`workflow/editor/IssueList.vue`，工具栏「问题」点开，发布弹窗里也用它）：

- 一行一个问题：级别图标、节点名（整张图的问题写「整个流程」）、文案。
- 文案按 `code` 取 `agentIssues.<CODE>`，用 `params` 插值；没有对应的键时用后端的 `message`。
- 点一行：选中并居中那个节点（`fitView({ nodes: [node] })`），打开配置面板，滚动到 `path` 对应的字段并聚焦。

**问题和字段的对应**：

- 编辑器里的 `issueIndex` 按 `node_id` 和 `path`（JSON Pointer）索引问题。
- 面板里每个字段用 `useFieldIssue(nodeId, path)` 取自己的问题，显示在字段下（`ElFormItem` 的 `error`）。
- 数组里的项按下标对：`/config/cases/2/condition/items/0/right`。
- 对不到字段的（`path` 为空，或面板里没有这个字段），显示在面板顶部。
- 问题只在保存后更新。本地修改了那个字段、还没保存时，它的问题先灰显，等响应回来再刷新。

### 4.7 撤销重做（`workflow/editor/history.ts`）

- 历史里存的是整张图的快照。不可变更新让没改的节点共用同一个对象，50 步的内存可以接受。
- 进历史的粒度：
  - 一次结构操作（新建、删除、连线、复制、整理布局）一条；
  - 一次拖动一条（拖动结束时）；
  - 配置面板里的输入，同一字段连续输入合成一条，失焦或停顿 1 秒后结束。
- 快捷键：Ctrl/⌘+Z 撤销，Ctrl/⌘+Shift+Z、Ctrl+Y 重做。只在画布或面板外框获得焦点时生效，输入框、CodeMirror 里用它们自己的撤销。
- 撤销、重做也走自动保存。`reload()`、用历史版本覆盖草稿之后清空历史。
- 表单模式下工具栏不显示撤销；表单的修改照样进历史，切到画布后可以撤销。

### 4.8 布局

- 新节点的位置：从节点库拖进来的，放在松手处（`screenToFlowPosition`）；点「+」接在某个出口后面的，放在源节点右侧 280px，和已有节点重叠时往下错开。
- 「整理」：`@dagrejs/dagre` 从左到右排（`rankdir: 'LR'`），节点间距和层间距是模块常量；容器内部单独排，再按内容撑开容器。整理是一次可撤销的操作。
- 节点尺寸取 Vue Flow 量到的 `measured`，量不到时用注册表里的默认尺寸。
- 缩放范围 0.25–2；初次打开 `fit-view`。网格吸附开（`snap-to-grid`，16px）。
- 视野（缩放、平移）不存进草稿。

### 4.9 容器节点（M2.4）

- 迭代、循环渲染成带标题栏的容器（`canvas/ContainerNode.vue`），右下角 `NodeResizer` 调大小，大小存进 `layout[id].width/height`。
- `body` 出口在容器内左侧，连向内部的第一个节点。内部没有出线的节点就是一轮的结束，不画结束节点。
- 在容器里新建节点：选中容器后从节点库拖进容器里，或点 `body` 出口的「+」。节点库按 `allowInContainer` 过滤：开始、结束、回复、人工输入、迭代、循环不能放进去。
- 已有的节点不能拖进拖出容器：子节点带 `extent: 'parent'`，拖不出去；容器外的节点放到容器上，也不改父节点。要挪就删了重建，免得连线跨边界。
- 运行时，容器内的节点卡片显示最近一轮的状态和「第 3 / 10 轮」；点开步骤详情能看每一轮（第 5.5 节）。

### 4.10 错误策略（M2.4）

`ErrorPolicyFields` 在支持的节点面板末尾：

| 字段 | 控件 | 对应 |
| --- | --- | --- |
| 重试 | 开关；打开后出现次数（1–3）和间隔（100–5000 毫秒） | `error_policy.retry` |
| 出错时 | 单选「终止运行」「输出默认值」「走失败分支」 | `error_policy.on_error` |
| 默认值 | 按这个节点的输出逐个生成常量输入，类型和输出一致 | `error_policy.default_output` |

- 选「走失败分支」时，卡片上多一个 `error` 出口，出口名「失败」；改回别的选项时，连在 `error` 出口上的线一并删除（同一次操作，可撤销）。
- 「终止运行」是默认值，不写 `error_policy`。
- M2.1–M2.3 期间这一组不出现。

## 5 调试面板

调试面板在编排页签右侧（第 1.3 节），要 `edit`。对话型和任务型各一种界面，共用运行状态、步骤详情和历史。

### 5.1 发起运行

1. `editor.flush()`，拿到最新的 `revision`。
2. `POST /agents/{id}/debug-runs`，请求体见 agent-v1.md 第 8 节；`draft_revision` 用第 1 步的值。
3. 202 返回 `{run_id, debug_session_id}`，立即订阅 `GET /runs/{run_id}/events`。

失败时：

| 响应 | 处理 |
| --- | --- |
| 412 | 再 `flush()` 一次后重发；还不行就按冲突处理（第 3.2 节） |
| 400 `GRAPH_INVALID` | 用 `problemIssues()` 取出问题，打开问题列表。调试按调试人的权限查资源，问题可能比保存时多 |
| 400 `RUN_INPUT_INVALID` | 输入字段下标红 |
| 429 `DEBUG_RUN_LIMIT` | 按错误码文案提示 |

运行中「发送」「运行」按钮变成「停止」：`POST /runs/{id}/cancel`，等 `run.end`（`status = cancelled`）后结束。

### 5.2 SSE 客户端（`packages/chat-ui/src/sse/`）

| 文件 | 内容 |
| --- | --- |
| `parser.ts` | 增量解析器：按 WHATWG 的 SSE 规则处理字节流。兼容 LF、CRLF、CR 三种行尾；多行 `data` 用换行拼接；支持 `event`、`id`（含 NUL 字符的忽略，空值清空上一个 id）、`retry`（只认纯数字）和以冒号开头的注释；空行派发事件；去掉开头的 BOM；不完整的行留到下一块 |
| `stream.ts` | `openEventStream(options)`：fetch、重连、空闲超时、关闭 |
| `index.ts` | 导出 |

```ts
interface EventStreamOptions {
  url: string;
  fetchImpl?: typeof fetch;
  headers?: Record<string, string>;        // 后台传 X-Requested-With
  lastEventId?: string;
  onEvent(event: { id: string; type: string; data: string }): void;
  isTerminal(type: string): boolean;        // run.end、run.error
  onHttpError?(status: number, response: Response): void;
  onRetry?(attempt: number, delayMs: number): void;
  idleTimeoutMs?: number;                   // 默认 45 秒
  signal?: AbortSignal;
}
interface EventStream {
  close(): void;
  readonly done: Promise<'terminal' | 'closed' | 'failed'>;
}
```

- 请求：`GET`，`credentials: 'include'`，`Accept: text/event-stream`。有上一个事件的 id 时同时带 `Last-Event-ID` 头和 `last_event_id` 查询参数（agent-v1.md 6.2 两种都认）。
- 收到终止事件（`run.end`、`run.error`）后关闭，不再重连。
- 重连：网络错误、服务端正常关闭但还没收到终止事件（比如暂停时空闲 10 分钟被关）、超过 `idleTimeoutMs` 没收到任何字节（注释 `: ping` 也算）时重连。间隔从 1 秒开始翻倍，最长 30 秒，加随机抖动；最多连续 10 次。收到任何事件后计数清零。
- 不重连的情况：204（规范里表示停止重连）、401、403、404 和其余 4xx，交给 `onHttpError`，`done` 为 `failed`。后台把 401、403 转给 `api/client.ts` 里同一套会话处理。
- `close()` 或 `signal` 中止时立即结束，`done` 为 `closed`。组件卸载时调用。
- 数字常量（超时、间隔、次数）提成模块常量，符合代码形状规则。

后台的接入在 `views/agents/debug/useRunStream.ts`：拼 `/api/admin/v1/runs/{id}/events`，把事件交给第 5.3 节的归并函数，暴露响应式的运行状态。

### 5.3 事件到界面（`packages/chat-ui/src/run/`）

`applyRunEvent(state, type, data)` 是纯函数，返回新状态。事件的数据类型从生成的类型里取（第 13.2 节第 1 条）。

| 事件 | 运行状态里改什么 | 调试面板 | 画布 |
| --- | --- | --- | --- |
| `run.start` | `status = running`（事件里没有时间戳，状态里不记开始时间） | 状态「运行中」；面板在状态变成 running 时记本地时间开始计时，结束后改显示服务端的 `elapsed_ms` | 清掉上次的节点状态 |
| `node.start` | 节点状态 `running` | — | 节点转圈 |
| `node.end` | 节点状态、耗时、token、错误 | 步骤列表更新 | 成功（绿勾和耗时）、失败（红叉和错误码文案）、跳过（整块置灰）、已暂停（黄色） |
| `retrieval.done` | 按 `paragraph_id` 去重并入引用 | 回答下方的「引用」 | — |
| `delta` | 按 `node_id` 追加到对应回复节点的文本，回复节点按第一次出现的顺序排 | 回答逐字出现 | — |
| `tool.call`、`tool.result` | 记进对应节点的工具调用（M2.3） | 步骤详情里的工具调用 | — |
| `tool.confirm_required`、`human_input.required` | 并入待处理项（按 `item_id` 去重） | 确认卡片、人工输入表单（第 5.7 节） | 节点黄色 |
| `run.end` | 终态；对话型收到过 `delta` 时保留分段，没收到过（流已过期，只收到合成的终止事件）时用 `answer`；任务型存 `outputs`；用量 | 状态「成功」或「已停止」；读数：耗时、输入/输出 token、花费（元） | — |
| `run.error` | 终态、错误码、能否重试 | 状态「失败」或「已中断」；错误文案按 `agentRuns.errorCodes.<CODE>`，没有时用 `message`；`retryable` 为真时附「重试」（用同样的输入再发一次） | 出错的节点标红 |

- 归并按事件 id 去重：断线续传可能补发，页面刷新后从头重放也要得到同样的结果。
- 收到 `run.end`（任何状态）或 `run.error` 时，还在 `running` 的节点改为 `cancelled`（已停止），已有结果的节点不动。终态之后晚到的 `run.start`、待处理项不会让运行回到运行中或已暂停。
- 状态短词和颜色：运行中（primary）、成功（success）、失败（danger）、跳过（info）、已暂停（warning）、已停止（info）、已中断（danger），文案在 `agentRuns.status.*`。
- 回答的 Markdown 按帧节流（`requestAnimationFrame`）：要显示的文本每帧最多更新一次，交给 `MarkdownContent` 渲染。

### 5.4 对话型与任务型

**对话型**（`ChatDebug.vue`）：

- 消息列表：用户的问题、助手的回答（Markdown）、回答下的「引用」（默认收起，展开后每条：文档名、标题路径、页码、分数）、回答末尾的读数和「详情」（打开运行详情）。
- 开始节点有 `inputs` 时，输入框上方有一块「输入」区（默认收起）：按字段声明生成表单，每轮都带上。
- 输入框：回车发送，Shift+回车换行；运行中变成「停止」。
- 「新会话」：清空消息，丢掉 `debug_session_id`，下一轮由服务端新建。会话变量随会话重来。
- `debug_session_id` 只存在内存里，刷新页面后从新会话开始；以前的轮次在「历史」里能找回（待确认 13.1 第 10 条）。

**任务型**（`TaskDebug.vue`）：

- 按开始节点的 `inputs` 生成表单（字符串用多行输入，数字用数字框，布尔用开关，字符串数组用多值输入），「运行」。
- 结果：`run.end.outputs` 逐项列出，字符串保留换行，对象和数组按格式化的 JSON 显示；读数同对话型。
- 运行中「运行」变成「停止」。

两种都有「历史」切换（第 5.8 节）。

### 5.5 运行详情与变量

**运行详情**（`RunDetailDrawer.vue`，M2.1）：

- 抽屉顶部：状态、开始时间、耗时、token、花费；失败时的错误文案。
- 步骤表（`GET /runs/{id}/steps`）：节点（图标和名称）、状态、耗时、token、开始时间。
  - 容器内的步骤缩进在容器的步骤下面，写「第 n 轮」。
  - 重试过的写「第 n 次」。
- 展开一行：输入、输出（预览，格式化的 JSON）、错误；「完整内容」按 `GET /runs/{id}/steps/{step_id}` 取完整值。
- M2.2 起，点画布上的节点，面板多一个「运行」页签，显示这个节点在当前运行里的步骤，内容同上。

**变量面板**（M2.2，`VariablesPanel.vue`）：`GET /runs/{id}/variables`，分组为系统、会话、各节点；每项显示名字、类型标签和值的预览，长值折叠。运行结束和暂停时自动拉一次。

### 5.6 单节点试跑、从这里往下跑（M2.2）

**单节点试跑**（面板头上的「试跑」，要 `edit`）：

1. `flush()`，再 `GET /agents/{id}/draft/nodes/{node_id}/refs` 取这个节点用到的引用和类型。
2. 弹窗按引用逐个生成输入：字符串用多行输入，数字用数字框，布尔用开关，对象和数组用 JSON 文本框（解析失败就地标红）。`sys.*` 不用填。
3. 上一次运行的变量池里有的值，先填进去。
4. 提交：`mode = single_node`、`node_id`、`node_inputs`（键是「节点 id.输出名」）。结果显示在这个节点的「运行」页签，画布上只有它一个节点有状态。

**从这里往下跑**（节点右键菜单和面板头的「从这里运行」）：

- 用当前调试会话里最近一次已结束的运行作为 `base_run_id`；没有时不出现。
- 提交 `mode = from_node`。不在选中节点下游的节点沿用基准运行的结果，不重跑，也没有步骤行（agent-v1.md 第 17 节）。画布按 `GET /runs/{id}` 返回的 `base_run_id` 取基准运行的步骤，把这些节点标成「沿用」（info）。
- 400 `BASE_RUN_INCOMPATIBLE` 按错误码文案提示，建议整张图重跑（提示里附「完整运行」按钮）。

### 5.7 确认卡片与人工输入（M2.3）

两种卡片都放在调试面板的消息流里（对话型）或结果区上方（任务型），刷新页面后按 `GET /runs/{id}` 的 `pending` 重画。

**确认卡片**（`ConfirmationCard.vue`）：

- 内容：工具名 / 操作名；参数（格式化的 JSON，不截断，看不见的字符写成标出来的转义）；有副作用时一个 warning 标签「有副作用」；截止时间的倒计时。
- 按钮：「执行」（有副作用时 danger）、「拒绝」。卡片本身就是确认，不再弹二次确认框。
- 提交 `POST /runs/{id}/confirmations`，`decisions` 只带这一项；返回剩下的待处理项。
- 409 `PENDING_ITEM_NOT_FOUND`、`RUN_NOT_PAUSED`（已超时或在别处处理过）：卡片改成「已处理」，再拉一次 `GET /runs/{id}`。

**人工输入表单**（`HumanInputCard.vue`）：

- 标题；`content` 按 Markdown 渲染并清洗（里面可能有上游模型的输出）；按 `fields` 生成表单，默认值已由服务端算好；按钮按 `actions` 的顺序和样式；截止时间的倒计时。
- 提交 `POST /runs/{id}/human-inputs`：`item_id`、`action_id`、`values`。400 `HUMAN_INPUT_INVALID` 时字段下标红。
- 倒计时到了以后按钮不可点，卡片改成「已超时」，等后续事件。

### 5.8 运行历史（M2.1）

- 「历史」列出自己在这个智能体上的调试运行（`GET /agents/{id}/debug-runs`，游标分页），新的在前。
- 每行：时间、方式（完整、单节点「节点名」、从「节点名」开始）、状态、耗时。
- 点一行：调试面板显示那次运行的回答或输出；M2.2 起画布按它的步骤画节点状态（`GET /runs/{id}/steps`）。还在运行或暂停的，重新订阅事件流。
- 空态「暂无运行记录」。

## 6 版本

**发布**（页头「发布」，要 `publish`）：

1. 点击后先 `flush()`，再按发布标准查一次（`GET /agents/{id}/draft/issues?scope=publish`，要 `edit`），弹窗里列出查到的问题。保存时资源只查存在性，权限类问题要这样才查得出来（agent-v1.md 第 4 节，另见第 13.2 节第 19 条）。没有 `edit`、接口失败，或查到的 `revision` 和当前草稿对不上时，退回列出最近一次保存返回的问题。`flush()` 失败时写「草稿未保存，不能发布」并附「重试」，「发布」不可点。
2. 弹窗：
   - 有 `error` 级问题时，列出问题（`IssueList`，点一行就关掉弹窗、把这份列表交给编辑器 `showIssues()` 并定位到节点），「发布」不可点；
   - 只有 `warning` 时照样列出，可以发布；
   - 「说明」多行输入，可空，最多 200 字符；
   - 发布按钮上方就近写：「发布后线上立即使用新版本」。
3. `POST /agents/{id}/publish`，带草稿的 `If-Match`。成功后提示「已发布 v4」，刷新智能体（读数和「有未发布的修改」跟着变）。
4. 412：打开时已经 `flush()` 过，弹窗开着时草稿改不了，直接关弹窗并按冲突处理（`reportConflict()`）。400 `GRAPH_INVALID`：用 `problemIssues()` 取出完整的问题，替换弹窗里的列表，同时交给 `showIssues()`。

没有改动时也能发布：发布人失去权限后，换一个有权限的人重新发布同一张图，正是这种情况。

**版本表**（版本页签，`CursorTable`）：

- 列：版本（「v3」，当前版本后接 success 标签「当前」）、说明、发布人（`useUserNames`）、发布时间。
- 行操作，按权限和状态出现：
  - 查看：都有；
  - 回滚：要 `publish`，不是当前版本时出现。`ConfirmAction`，说明写「线上立即改用 v3，草稿不变」。目标版本引用的资源不在了，或者它的发布人失去了权限时，回滚被拒（400，agent-v1.md 12.4）：弹窗列出问题，有 `edit` 时附「覆盖草稿」，修好再发布；
  - 覆盖草稿：要 `edit`。`ConfirmAction`，说明写「当前草稿会被 v3 替换，未发布的修改会丢失」。成功后编辑器 `reload()`；
  - 对比：M2.2，和当前草稿比。
- 没发布过时空态「暂无版本」。

**查看历史版本**：

- 全屏弹窗，`GET /agents/{id}/versions/{version_id}` 取图。
- M2.1 只有简单形状：显示只读表单。M2.2 起显示只读画布：不能拖、不能连线，能选中节点看只读面板。
- 弹窗右上角有「对比」和「覆盖草稿」，权限同版本表。

**版本对比**（M2.2，`versions/graphDiff.ts` 加 `VersionDiff.vue`）：

- `diffGraphs(a, b)` 是纯函数，按节点 id 对齐，忽略 `layout`。结果：新增的节点、删除的节点、修改的节点（逐项列出 JSON 路径和前后值）、新增和删除的连线、会话变量的变化。
- 显示成按节点分组的列表，节点名用新的一侧的 `title`；值超过 200 字符时折叠。
- 画布上的着色对比以后再做（待确认 13.1 第 5 条）。

## 7 授权与设置

- 授权页签：`<ResourceGrantPanel resource-type="agent" :resource-id="agent.id" />`，转移所有者也在面板里。
- 设置页签（要 `edit`）：
  - 名称（`nameIssue`）、描述，「保存」只提交改过的字段（`PATCH`）；
  - 类型只读显示。
- 删除在页头（要 `delete`）：`ConfirmAction`，说明写「删除后前台不能再使用，草稿和版本一起删除，不能恢复」；成功后回列表。
- 详情页 404（被删、权限被收回）时整页换成「智能体不存在或无权访问」，和知识库一致。

## 8 文案

`apps/admin/locales/` 下新增领域目录，每个目录一个同名顶层键，外加共用的 `errors`（`plugins/i18n.test.ts` 的规则）：

| 目录 | 顶层键 | 内容 | 归属 |
| --- | --- | --- | --- |
| `agents/` | `agents` | 列表、新建、页头读数、页签名、设置、删除、类型名（对话型、任务型），`notFound`；接口错误 `errors.AGENT_NOT_FOUND`、`AGENT_VERSION_NOT_FOUND`、`AGENT_KIND_MISMATCH`、`DSL_VERSION_UNSUPPORTED`、`AGENT_NOT_PUBLISHED`、`GRAPH_INVALID` | FA1 |
| `agentNodes/` | `agentNodes` | 节点类型名、悬停说明、出口名、各面板的字段名、输出名的显示名、变量类型名、运算符 | FA2b（M2.1），FC2（M2.2 起） |
| `agentCanvas/` | `agentCanvas` | 工具栏、节点库分组、保存状态、变量选择器、模板编辑器 | FA2b（M2.1），FC1（M2.2 起） |
| `agentEditor/` | `agentEditor` | 冲突弹窗、问题列表、离开确认、编辑器的错误提示 | FA2a |
| `agentIssues/` | `agentIssues` | 问题码 `agentIssues.<CODE>`，带 `params` 插值，全部取值见 agent-v1.md 第 4 节 | FA2a |
| `agentRuns/` | `agentRuns` | 调试面板、运行和步骤的状态、确认卡片、人工输入、运行错误码 `agentRuns.errorCodes.<CODE>`（agent-v1.md 9.2，它们不是接口错误）；接口错误 `errors.RUN_NOT_FOUND`、`RUN_STEP_NOT_FOUND`、`RUN_NOT_PAUSED`、`PENDING_ITEM_NOT_FOUND`、`RUN_ALREADY_ENDED`、`RUN_INPUT_INVALID`、`HUMAN_INPUT_INVALID`、`BASE_RUN_INCOMPATIBLE`、`DEBUG_RUN_LIMIT` | FA3b |
| `agentVersions/` | `agentVersions` | 版本表、发布弹窗、回滚、覆盖草稿、对比 | FA4 |
| `agentContainers/` | `agentContainers` | 迭代、循环的面板字段和卡片，画布上每一轮的徽标（「第 n / 总数 轮」）；类型名、出口名在 `agentNodes` 里 | FX1（M2.4） |

- 全局 `locales/zh-CN.yaml` 和 `en.yaml`（骨架）：`menus.agents` 改成「智能体」；core 的接口错误 `errors.ETAG_MISMATCH`、`errors.PRECONDITION_REQUIRED`。
- 工具绑定的接口错误（如 `TOOL_BINDING_IN_USE`）归 toolhub 的文案目录，见 toolhub-v1.md。
- 审计：agent-v1.md 第 19 节的动作（`agent.create`、`agent.update`、`agent.delete`、`agent.publish`、`agent.rollback`、`agent.draft.restore`、`runtime.confirmation`、`runtime.human_input`），骨架照知识库的做法在 `components/audit/catalog.ts` 加 `agent`、`runtime` 两个类别，文案进 `locales/audit/`。
- vue-i18n 会解析 `{`、`}`、`@`、`|`：文案里不能直接写 `{{#…#}}` 这样的模板原文，要写时用 `{'{'}` 转义；「Recall@5」那种写法见 admin-knowledge-v1.md 第 8.2 节。
- 问题码、运行错误码的翻译齐全由测试保证（第 11.4 节）。

## 9 界面规范的落实

规范见 `AGENTS.md`「界面规范」。下面是这些页面上容易违反的地方和做法：

| 规范 | 容易违反的地方 | 做法 |
| --- | --- | --- |
| 页头只有标题 | 详情页想写「配置你的智能体……」 | 页头只有名称；类型、版本放在读数行 |
| 区块标题按需 | 调试面板想加「调试预览」标题，面板里再分「输入」「输出」 | 面板顶部只有对话型 / 任务型的内容和「历史」切换；表单的分组标题只在多组同类字段时出现 |
| 计数只出现一次 | 问题列表头写「共 3 个问题」，工具栏又写「问题 3」 | 只在工具栏写；版本、历史的总数只在分页条 |
| 筛选不加字段标签 | 列表的类型筛选写「类型：全部」 | 占位「类型」，选中后显示值 |
| 读数只写指标名和数值 | 运行读数写「本次运行共耗时 3.2 秒」 | 「耗时 3.2 秒」「输入 1,024 tokens」「花费 0.012 元」 |
| 约束交给控件 | 面板里写「范围 1–10」「最多 20 个」「名字只能用小写字母」 | 数字框的 min、max，列表到上限后「添加」不可点，名字用输入掩码 |
| 不写操作说明 | 空画布写「从左侧拖入节点」；模板编辑器写「输入 {{ 插入变量」；卡片写「点击配置」 | 画布不会空（总有开始节点）；插入靠 `{x}` 按钮和输入 `{{` 时弹出的选择器；卡片未配置就不显示那一项，问题靠红点 |
| 风险提示就近 | 想在编排页顶部挂「发布后立即生效」的横幅 | 写在发布弹窗里、按钮上方；回滚、覆盖草稿、删除写在确认框里；副作用写在确认卡片上；「仍然保存」的后果写在冲突弹窗的按钮上方 |
| 空态一句话 | 历史空时写一段如何调试的说明 | 「暂无运行记录」「暂无版本」「暂无可用变量」 |
| 状态自解释 | 节点状态旁加解释句 | 颜色加短词；节点只显示图标和耗时，悬停才显示错误文案 |
| 不加眉标和装饰副标题 | 节点卡片顶部加英文类型名「LLM」 | 只用图标和中文类型名；节点 id 只在面板头以灰色小字出现，因为模板里引用的就是它 |

例外，需要说明理由：

- **节点库的悬停说明**：节点类型多，名字（如「参数提取」）看不出做什么；说明只在悬停时出现，属于「可发现性靠悬停态」，不常驻（待确认 13.1 第 8 条）。
- **新建弹窗的「创建后不能修改」**：类型选错的后果不可逆，控件本身表达不了，按风险提示就近写。

## 10 代码结构与文件归属

### 10.1 目录

```text
frontend/packages/api-client/src/
  meta.ts                                       # requestWithMeta()、problemIssues()
frontend/packages/chat-ui/src/
  sse/parser.ts, stream.ts, index.ts            # 第 5.2 节
  run/types.ts, reducer.ts, index.ts            # 第 5.3 节
  markdown.ts                                   # MarkdownContent、renderMarkdownVNodes()
frontend/apps/admin/src/
  api/agents.ts, agentRuns.ts, toolBindings.ts  # 接口封装；toolBindings 在 M2.3
  views/agents/
    AgentListView.vue, AgentDetailView.vue, tabs.ts
    list/      AgentTable.vue, AgentCreateDialog.vue
    detail/    AgentHeader.vue, AgentReadouts.vue, AgentTabs.vue
    build/     BuildTab.vue, BuildToolbar.vue, SimpleForm.vue
    debug/     DebugPanel.vue, ChatDebug.vue, TaskDebug.vue, RunReadouts.vue,
               RunDetailDrawer.vue, RunStepsTable.vue, RunHistory.vue,
               VariablesPanel.vue, SingleNodeDialog.vue, useRunStream.ts,
               useDebugSession.ts, pending/ConfirmationCard.vue, pending/HumanInputCard.vue
    versions/  VersionsTab.vue, VersionTable.vue, PublishDialog.vue, VersionViewer.vue,
               RestoreDraftAction.vue, RollbackRejectedDialog.vue, VersionDiff.vue, graphDiff.ts
    settings/  SettingsTab.vue
  workflow/
    dsl/       types.ts, graph.ts, scope.ts, template.ts, conditions.ts, ids.ts, nodeIo.ts, connect.ts
    editor/    useDraftEditor.ts, history.ts, autosave.ts, issues.ts, conflict.ts, IssueList.vue,
               ConflictDialog.vue, draftState.ts, draftSaver.ts, draftChanges.ts, leaveGuard.ts
    controls/  VariablePicker.vue, TemplateEditor.vue, templateDecorations.ts,
               ConditionEditor.vue, ValueOrRefInput.vue, FieldDeclEditor.vue,
               ModelField.vue, KnowledgeBaseSelect.vue, RetrievalOptionsFields.vue,
               LimitsFields.vue, RunLimitsFields.vue, ErrorPolicyFields.vue
    nodes/     registry.ts, spec.ts, <type>/index.ts, <type>/<Type>Card.vue, <Type>Panel.vue
    canvas/    WorkflowCanvas.vue, mapping.ts, connect.ts, NodeFrame.vue, ContainerNode.vue,
               Palette.vue, Inspector.vue, GraphSettings.vue, layout.ts, shortcuts.ts
  testing/vueflow.ts                            # 第 11.2 节
```

文件超过 400 行、函数超过 60 行就拆。各面板按字段组拆成小组件，照知识库设置页的写法。

### 10.2 前提

前端第一批开工前，后端要先合并 DSL 的 Pydantic 模型和 M2.1 接口的签名，再跑 `make gen-api`，生成的类型里要有图、节点配置、问题、事件这几类（第 13.2 节第 1 条）。接口可以先返回假数据，类型必须是最终的。

### 10.3 分批与归属

每个文件只属于一个组，测试文件跟着被测文件走。需要改别人的文件时不要动手，写进报告。

**第一批（M2.1）**

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| 骨架（主控） | `router/routes.ts`、`router/menu.ts`、`routes.test.ts`、`layouts/AdminLayout.vue`（`fullHeight`）、`packages/api-client/src/meta.ts`、`api/agents.ts`、`api/agentRuns.ts`、`views/agents/tabs.ts`、各页签的占位组件、`workflow/dsl/types.ts`、`workflow/nodes/spec.ts`、`registry.ts`（空表）、全局文案、`styles/tailwind.css`（层序）、`components/audit/catalog.ts` 与 `locales/audit/`、`package.json` 的依赖（CodeMirror、markdown-it，`chat-ui` 加 `@agent-platform/api-client`） | 路由、接口封装、页签契约、注册表接口、依赖 |
| 契约（主控） | `workflow/editor/context.ts`（编辑器对外的部分）；占位：`useDraftEditor.ts`、`issues.ts`、`IssueList.vue`、`ConflictDialog.vue`、`dsl/graph.ts`（`GraphOp`）、`dsl/scope.ts`、`dsl/template.ts`、`nodes/index.ts`、`build/SimpleForm.vue`、`debug/DebugPanel.vue`、`versions/PublishDialog.vue`、`chat-ui` 的 `sse/stream.ts`、`run/types.ts`、`run/reducer.ts`、`markdown.ts`；`testing/draftEditor.ts`、`mount` 的 `provide` 选项 | 组之间互相调用的签名、props、emits 先定死，占位由对应的组实现 |
| FA1 资源页面 | `views/agents/AgentListView.vue`、`AgentDetailView.vue`、`list/`、`detail/`、`settings/`、`locales/agents/` | 列表、新建、详情框架（页头、读数、页签、删除）、设置、授权页签接入 |
| FA2a 编辑器内核 | `workflow/dsl/`（除 `types.ts`）、`workflow/editor/`（除 `context.ts`）、`workflow/nodes/{start,agent,answer,end}/`、`nodes/index.ts`、`locales/agentIssues/`、`locales/agentEditor/` | 图的操作、可用变量、模板切分、运算符表、草稿编辑器（加载、自动保存、冲突、历史、问题索引、问题列表）、四种节点的登记、和后端的共用样例测试 |
| FA2b 表单与控件 | `workflow/controls/`（除 `ConditionEditor`、`ValueOrRefInput`、`ErrorPolicyFields`）、`views/agents/build/`、`locales/agentNodes/`、`locales/agentCanvas/` | 编排页签、工具栏、简单表单、变量选择器、模板编辑器和其余控件。`action=use` 的列表由主控在集成时接上：`api/modelHub.ts` 的 `listUsableModels`、`listUsableRoutes`，`components/model/useTargetCatalog.ts` 的 `provideTargetCatalog`（编辑器页面调用，`ModelTargetSelect` 从这里取选项） |
| FA3a SSE 与事件归并 | `packages/chat-ui/src/sse/`、`run/`（除 `types.ts`）、`markdown.ts`、`index.ts` | SSE 客户端、事件归并、Markdown 渲染 |
| FA3b 调试面板 | `views/agents/debug/`（除 `VariablesPanel`、`SingleNodeDialog`、`pending/`）、`locales/agentRuns/` | 对话型和任务型调试、运行详情、历史 |
| FA4 版本 | `views/agents/versions/`（除 `VersionDiff.vue`、`graphDiff.ts`）、`locales/agentVersions/` | 发布弹窗、版本表、回滚、覆盖草稿、只读查看（表单） |

验收：

1. 有 `agent.create` 的搭建者能新建对话型智能体，在表单里选有「使用」授权的模型、写提示词、绑知识库（不需要 `model.read`），自动保存后刷新页面内容还在。
2. 在调试面板里多轮对话，回答流式出现，引用和步骤详情能看到；停止能生效；运行历史能找回。
3. 任务型：声明两个输入，运行后看到输出。
4. 两个标签页同时改同一个草稿，后保存的一方弹出冲突，两种选择都符合预期。
5. 发布弹窗列出问题、点问题能定位到字段；发布、回滚、覆盖草稿符合预期。
6. 只有 `view` 的人看到只读表单、没有调试面板和发布；只有 `manage_any` 的人只看到授权页签和删除。

**第二批（M2.2）**

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| 骨架（主控） | `package.json`（`@xyflow/vue`、`@dagrejs/dagre`）、`api/agents.ts` 与 `api/agentRuns.ts` 的新接口、`nodes/spec.ts` 的卡片和面板 props、`nodes/index.ts`（按目录自动登记）、`registry.ts`（`CURRENT_MILESTONE`）、`nodes/nodes.test.ts`、`canvas/runBridge.ts`；占位：`canvas/WorkflowCanvas.vue`、`debug/NodeRunTab.vue` | 依赖、接口封装、契约（第 15 节） |
| B1 后端 | agent-v1.md 第 17 节的单节点试跑、从这里往下跑、节点引用、变量池 | 两个接口、两种调试方式 |
| FC1 画布内核 | `workflow/canvas/`（除 `runBridge.ts`、`ContainerNode.vue`）、`testing/vueflow.ts`、`build/BuildTab.vue`、`build/BuildToolbar.vue`、`workflow/dsl/`（除 `types.ts`）、`workflow/editor/`、`locales/agentCanvas/`、`locales/agentEditor/` | 画布、映射、连线检查、节点外框、节点库、配置面板容器、流程设置、整理布局、快捷键、撤销重做、问题定位、表单和画布的切换 |
| FC2a 内容节点 | `workflow/nodes/` 里的 `start`、`agent`、`answer`、`end`、`llm`、`knowledge_retrieval`、`template`，`workflow/controls/`（除下一行的两个），`views/agents/build/` 里除 `BuildTab`、`BuildToolbar` 以外的文件，`locales/agentNodes/` | 七种节点的卡片和面板 |
| FC2b 逻辑节点 | `workflow/nodes/` 里的 `if_else`、`question_classifier`、`parameter_extractor`、`variable_assigner`，`workflow/controls/ConditionEditor.vue`、`ValueOrRefInput.vue`，`locales/agentLogic/`（新建） | 四种节点的卡片和面板、条件编辑器、取值输入 |
| FC3 调试联动 | `views/agents/debug/`（除 `pending/`）、`locales/agentRuns/` | 画布上的节点状态、节点「运行」页签、变量面板、单节点试跑、从这里运行 |
| FC4 版本 | `views/agents/versions/`、`locales/agentVersions/` | 只读画布、对比 |

验收：

1. 在画布上搭出「开始 → 问题分类 → 两个大模型 → 回复」，跑通。画布上能看到各节点状态，没走的分支置灰。
2. 同一个智能体用表单和画布交替编辑，发布出的快照一致（和后端的验收对应）。
3. 连线检查拒绝环、跨容器和重复；撤销重做覆盖新建、删除、连线、拖动、面板修改。
4. 单节点试跑、从这里往下跑、变量面板可用；版本对比列出改动。

**第三批（M2.3）**：依赖 toolhub 的接口（toolhub-v1.md）。

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| 骨架（主控） | `api/toolBindings.ts` | 绑定、工具、操作、凭据的接口封装 |
| FT1 节点 | `workflow/nodes/{tool,human_input,http_request}/`、智能体面板和表单里的「工具」、绑定弹窗、`locales/agentNodes/` | 三种节点的卡片和面板、工具绑定 |
| FT2 待处理项 | `views/agents/debug/pending/`、`locales/agentRuns/` | 确认卡片、人工输入表单、刷新后重画 |

验收：

1. 智能体绑一个 MCP 工具，调试时模型调用它；有副作用的操作出现确认卡片，执行、拒绝、超时三种结果都正确。
2. 人工输入节点按按钮走不同出口，刷新页面后表单还在。
3. HTTP 请求节点的主机里写占位符时就地标红。

**第四批（M2.4）**

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| FX1 容器 | `workflow/canvas/ContainerNode.vue`、`workflow/nodes/{iteration,loop}/`、`dsl/scope.ts` 里容器的部分 | 容器、迭代和循环的面板、每轮的状态 |
| FX2 其他 | `workflow/nodes/{aggregator,subflow}/`、`workflow/controls/ErrorPolicyFields.vue`、`dsl/scope.ts` 里失败分支的部分、`locales/agentNodes/` | 聚合、子流程、错误策略 |

`dsl/scope.ts` 在这一批由 FX1、FX2 分函数改，主控合并。

验收：迭代、循环跑通，并显示每轮状态；失败分支的下游能用 `error_code`；子流程的输入按目标智能体生成。

### 10.4 工程约束

同 admin-knowledge-v1.md 第 6 节，另加：

- 画布、CodeMirror 的交互逻辑尽量写成纯函数（`dsl/`、`canvas/mapping.ts`、`canvas/connect.ts`、`canvas/layout.ts`、`controls/templateDecorations.ts`），组件只做接线，方便在 jsdom 里测。
- 不直接 import `@vueuse/core`；不在节点卡片里放输入控件（配置都在面板里），免得和拖动冲突。
- 只跑自己相关的检查：`pnpm exec vitest run <测试文件>`、`pnpm exec eslint <文件>`、`pnpm exec prettier --check <文件>`、`pnpm exec stylelint <样式文件>`、`pnpm --filter @agent-platform/admin typecheck`；`chat-ui` 跑 `pnpm --filter @agent-platform/chat-ui typecheck`。不跑全量。

## 11 测试

### 11.1 组件测试

- 用 `src/testing` 的 `mount`、`signIn`、`flush`、`findByText`、`typeInto`、`probeTableColumns`；接口用 `vi.mock('@/api/agents')` 等替换；等待用 `vi.waitFor`。
- 每个页面至少覆盖：
  - 权限分支：有、无动作时页签、按钮、调试面板出不出现；
  - 主流程；
  - 错误码文案；
  - 表格列（`probeTableColumns`）。
- 编辑器：自动保存的节流（假定时器）、请求期间的修改、412 的两种选择、离开路由前的保存、只读模式。
- 简单表单：每个字段改的是第 3.3 节表里的 DSL 路径；`issues` 显示在对应字段下。

### 11.2 画布

`@xyflow/vue` 要量真实的 DOM 才能画连线，jsdom 缺这些（官方测试文档）：

- `ResizeObserver`；
- `DOMMatrixReadOnly`；
- `offsetWidth`、`offsetHeight`；
- SVG 的 `getBBox`；
- 拖动用的 d3-drag 要真浏览器。

做法：

- `src/testing/vueflow.ts` 提供 `mockVueFlow()`，照官方文档补上前四项。只在画布的测试里调用，不放进全局 `setupFiles`，免得影响别的测试。
- 挂载画布时给容器定宽高（800×600），关掉 `nodes-draggable` 和 `pan-on-drag`，连线用 `vi.waitFor` 等它画出来。
- 交互逻辑不经 Vue Flow 测：
  - `mapping.ts`：DSL 到节点和连线、容器排序、变更到操作的翻译；
  - `connect.ts`：第 4.6 节表里的每一种拒绝；
  - `graph.ts`：每个操作；
  - `history.ts`：合并粒度、上限、清空；
  - `layout.ts`：整理后没有重叠、容器撑开；
  - `scope.ts`：见第 11.4 节。
- 拖动、框选、缩放这类真实交互，本期靠手工验收，不引入浏览器端到端测试（待确认 13.1 第 6 条）。

CodeMirror 在 jsdom 里量不到布局：

- 占位符识别和装饰的计算放在 `templateDecorations.ts` 里，用纯函数测；
- 挂载测试只测值的读写和插入。缺的 `Range.prototype.getClientRects`、`getBoundingClientRect` 在测试里补空实现。

### 11.3 SSE 客户端与事件归并

`packages/chat-ui/src/sse/*.test.ts`、`run/*.test.ts`，在 `packages` 项目里跑。`fetchImpl` 注入一个返回 `ReadableStream` 的假实现。

| 场景 | 断言 |
| --- | --- |
| 字节流在任意位置切块（含多字节汉字、行尾的 CR 和 LF 被拆开） | 事件一条不多一条不少，内容一致 |
| LF、CRLF、CR 行尾；多行 `data`；注释；`id`（含 NUL、空值）、`retry`；开头的 BOM | 按规范解析 |
| 网络中断 | 带上一个事件的 id 重连（请求头和查询参数都有），退避间隔递增 |
| 收到 `run.end`、`run.error` | 关闭，不再重连 |
| 服务端关闭但没收到终止事件 | 重连 |
| 空闲超时（假定时器） | 中止后重连；收到 `: ping` 时不超时 |
| 204、401、404 | 不重连，回调 `onHttpError` |
| `close()`、`signal` 中止 | 立即结束 |
| 事件归并：重放、乱序补发、重复 | 结果和只收一次相同 |
| 多个回复节点的 `delta` 交替到达 | 按回复节点分段，顺序按第一次出现 |
| `MarkdownContent` | 原始 HTML、`<script>` 显示成文字；`javascript:` 等链接不成链接、文字保留；不出现 img；style 只在表格单元格上且只有对齐；代码块语言里的注入不进 class |
| `requestWithMeta()`（`packages/api-client`） | 返回响应体和 `ETag`；400 时 `problemIssues()` 取到 `issues`，其余字段和 `request()` 解析的一致；401、403 照样回调 |

### 11.4 和后端约定一致

| 测试 | 断言 |
| --- | --- |
| 注册表覆盖 | OpenAPI 里节点类型枚举的每个值，要么在注册表里，要么在「暂不支持」名单里（M4 起名单是空的） |
| 共用样例 | 用 `import.meta.glob` 读 `docs/api/dsl-fixtures/`（jsdom 里 `import.meta.url` 不是 file 地址，拼不出磁盘路径；缺文件直接报错，不跳过；agent-v1.md 第 21 节，后端用同一组测校验）：本地推导出的各节点可用变量和样例的期望一致；`connectionIssue()` 对样例里每条线报出的问题码，是期望问题的子集。第 13.2 节第 2 条补的各项（节点输出、占位符识别）加进来后一并断言 |
| 默认配置 | 每种节点的 `defaultConfig()` 放进一张最小的图，保存草稿时不会因结构错误被拒（在后端的样例里也加这一组） |
| 文案覆盖 | 问题码枚举的每个值都有 `agentIssues.<CODE>`；运行错误码枚举的每个值都有 `agentRuns.errorCodes.<CODE>`；节点类型都有类型名和悬停说明 |
| 运算符表 | `dsl/conditions.ts` 的「类型 → 运算符」和 agent-v1.md 2.7 一致（第 13.2 节第 2 条，写进共用样例） |

## 12 里程碑

| 里程碑 | 后台页面做什么 |
| --- | --- |
| M2.1 | 列表、新建、详情框架、设置、授权；草稿编辑器（自动保存、冲突、问题）；简单模式表单；模板编辑器、变量选择器；调试面板（对话型、任务型、运行详情、历史）；SSE 客户端、事件归并、Markdown；发布、版本表、回滚、覆盖草稿、只读查看（表单） |
| M2.2 | 画布、节点注册表、七种新节点的卡片和面板、条件编辑器、流程设置（会话变量、运行上限）、连线检查、问题定位、撤销重做、整理布局；画布上的运行状态、变量面板、单节点试跑、从这里往下跑；只读画布、版本对比 |
| M2.3 | 工具、HTTP 请求、人工输入节点；智能体节点和表单里的工具绑定；确认卡片、人工输入表单 |
| M2.4 | 容器节点（迭代、循环）、聚合、子流程；错误策略和失败分支 |
| M3 | 代码节点（executor-v1.md 第 11 节）；函数工具的页面（M3.2，在工具中心里） |
| 以后 | API Key、线上运行日志（M5）；画布注释、多选复制粘贴、画布上的版本着色对比 |

## 13 待确认（已定）

2026-12-22 已定：全部按推荐做法。

### 13.1 需要拍板的

1. **编排页的版式**：推荐保留左侧菜单，编排页签占满内容区；另一种是进入编排后隐藏左侧菜单，全屏编辑。
2. **菜单名**：推荐把「智能体管理」改成「智能体」，和页头标题、知识库的叫法一致。
3. **模板编辑器**：推荐用 CodeMirror 6，占位符能显示成整块标签；另一种是普通多行输入框加插入按钮，体积小，但只能显示原文。
4. **撤销重做**：推荐 M2.2 做，覆盖画布结构和配置面板的修改，最多 50 步；另一种是不做，只靠版本和草稿覆盖找回。
5. **版本对比**：推荐 M2.2 做「变更列表」，画布上的着色对比以后再做。
6. **端到端测试**：推荐本期不引入 Playwright，画布交互靠纯函数测试和手工验收，等 M5 前台一起引入。
7. **Markdown 渲染**：推荐 `chat-ui` 加 markdown-it 15，前后台共用。
8. **节点库的悬停说明**：推荐保留，作为界面规范的例外；另一种是只显示类型名。
9. **草稿冲突**：推荐弹窗里给「载入最新」和「仍然保存」两个选择；另一种是只能载入最新，更安全，但本地修改会丢。
10. **调试会话刷新后**：推荐不保留，以前的轮次在历史里找回；另一种是按智能体存在 `sessionStorage` 里，刷新后接着聊。
11. **自动布局**：推荐 `@dagrejs/dagre` 3（MIT）；不用 elkjs（EPL-2.0 或 GPL-3.0）。
12. **容器**：推荐 v1 不支持把已有节点拖进拖出容器，只能在容器里新建。
13. **节点 id**：推荐创建后不能改，显示名用 `title`；改 id 要同时改写所有引用，留到以后。
14. **会话变量和运行上限放在哪**：推荐放在工具栏的「流程设置」里；另一种是放在开始节点的面板里，少一个入口，但它们不属于开始节点。

### 13.2 对共享约定（agent-v1.md）的修改建议（已采纳）

下面 20 条已于 2026-12-22 全部并入 agent-v1.md，本文正文按改后的约定写。两处落地时有调整：第 17 条用 400 `GRAPH_INVALID`，业务校验沿用仓库的 400；第 9 条同样用于工具列表 `GET /tools?action=use`。

1. **事件和枚举进 OpenAPI**：第 21 节的契约测试只写了「OpenAPI 里有 DSL 的全部 schema」。前端类型不手写，建议另外导出：
   - SSE 各事件 `data` 的模型：在 events 端点的 `text/event-stream` 响应里声明成各事件的联合；
   - 问题码 `IssueCode`、运行错误码 `RunErrorCode`、节点类型 `NodeType`：做成枚举。文案覆盖测试靠这几个枚举。
2. **共用样例补几项**：第 21 节的样例（`docs/api/dsl-fixtures/`）带 `shape`、`issues` 和各节点能用的变量。建议再带：
   - 各节点的输出名和类型，前端注册表的 `outputs()` 对照它；
   - 模板占位符的识别样例：哪些字符串算占位符、哪些原样保留；
   - 条件运算符表：类型 → 运算符；
   - 每种节点的默认配置放进一张最小的图，保存时不被拒。
3. **`GET /agents/{id}` 带 `draft_updated_by`**：冲突弹窗要写是谁改的。表里有这一列（11.1），第 8 节的接口只写了「草稿的 `revision` 和更新时间」。
4. **`PUT draft` 的响应带 `has_unpublished_changes`**：每次自动保存后，页头的「有未发布的修改」要跟着变，免得再拉一次智能体。
5. **步骤接口的字段**：第 8 节没定 `GET /runs/{id}/steps` 每项的字段。建议：`{id, node_id, node_type, status, attempt, parent_step_id, iteration_index, started_at, ended_at, elapsed_ms, tokens: {input, output}, input_preview, output_preview, error: {code, message}}`。
6. **`node.end` 带容器上下文**：跳过的节点只发 `node.end`、不发 `node.start`，而 `node.end` 没有 `parent_step_id`、`iteration_index`，容器内被跳过的节点对不上是哪一轮。建议 `node.end` 也带这两个字段。
7. **调试运行的列表项**：`GET /agents/{id}/debug-runs` 的每项建议带 `mode`、`node_id`、`base_run_id`、`debug_session_id`、`status`、`created_at`、`elapsed_ms`、`usage`，历史里要写「单节点 · 节点名」。`GET /runs/{id}` 已经返回 `base_run_id`（第 17 节），建议也带 `mode`、`node_id`。
8. **单节点、从某节点运行时 `inputs` 可选**：这两种方式用不到开始节点的输入。建议 `inputs` 只在 `mode = full` 时按声明校验。
9. **模型列表的权限**：18.4 给模型、路由列表加了 `action=use`，但这两个接口现在要 `model.read`（`app/model_hub/api/deps.py` 的 `read_guard`）。默认只有「搭建者」角色有它，被授了 `edit` 的其他人在画布里拉不到模型。建议带 `action=use` 时只要求登录，按使用授权过滤，和知识库列表一样。子流程的目标同理：建议 `GET /agents` 支持 `action=use` 和 `published=true`（M2.4）。
10. **子流程的输入输出**（M2.4）：面板要按目标智能体生成输入、算输出。建议有一个接口给出目标当前版本的 `inputs`（字段声明）和 `outputs`（名字和类型），不用前端解析它的整张图。
11. **工具绑定列表带操作结构**（M2.3）：工具节点的面板要按操作的 `input_schema` 生成参数、按 `output_schema` 算输出。建议 `GET /agents/{id}/tool-bindings` 的每项直接带启用的操作的 `operation`、`title`、`input_schema`、`output_schema`、`side_effect`、`timeout_ms`，不用每个绑定再拉一次操作列表。
12. **`refs` 接口的结构**（M2.2）：建议返回 `[{ref: [ns, name], type, source}]`，`source` 取 `sys`、`conv`、`start`、`node`、`container`，前端据此决定哪些要手填（`sys` 不用）。
13. **连线类问题的定位**：`EDGE_DANGLING`、`HANDLE_UNKNOWN` 指的是一条线，只有 `node_id` 对不准。建议问题加可选的 `edge: {source, source_handle, target}`。
14. **`layout` 允许缺项**：建议后端接受 `layout` 里缺某些节点的位置（比如接口或别的客户端建的图），前端按自动摆放补上，不报结构错误。
15. **上限的取值范围**：
    - 智能体节点的 `limits`、大模型的 `max_output_tokens`：3.2 写「上限见架构文档 10.3」，10.3 只有默认值。建议在 schema 里写死上限（`le`），经 OpenAPI 带出来，前端直接用作 `max`；
    - 图上的 `limits`：上限是平台配置的 2 倍（第 20 节），随配置变，schema 表达不了。建议草稿响应带 `limit_bounds: {max_node_executions, timeout_seconds, max_run_tokens}`，每项 `{default, max}`，按智能体的类型给。
16. **版本详情带 `shape`**：只读查看时要决定用表单还是画布。
17. **回滚被拒的响应**：12.4 写了「返回 422 和问题列表」，没写错误码。建议用 `GRAPH_INVALID` 加 `issues`，`node_id`、`path` 指向目标版本的图，前端沿用同一个问题列表。
18. **HTTP 请求的表单体**：`body.kind = form` 时 `content` 是一个模板字符串，用户只能手写 `a=1&b=…`。建议 `form` 时改成 `[{name, value}]`，和 `query`、`headers` 一样。
19. **发布前的完整检查（可选）**：保存时资源只查存在性，发布弹窗打开时看不到权限类问题，点了发布才知道。建议加一个不改数据的检查接口，比如 `GET /agents/{id}/draft/issues?scope=publish`，返回 200 `{revision, issues}`。没有它，第 6 节的发布流程照样能用。
20. **架构文档 7.3 要同步**：那里写的是「订阅用浏览器原生的 EventSource」，本文改用 fetch（理由见第 0 节）。建议加进第 23 节「与架构文档的差异」，集成时一起改。

## 14 实现时定下的细节（M2.1）

M2.1 实现时补充或改动的地方，前面各节已就地改过的不再重复。和前面冲突时以这里和代码为准。

**资源页面**

- 「有未发布的修改」：拉回的智能体和编辑器的 `meta` 谁后到用谁；拉回的 `draft_revision` 比 `meta.revision` 旧时不用，免得被保存前的旧结果盖掉。没发布过时只显示「未发布」。
- 只有 `agent.manage_any` 的人：`GET /agents/{id}` 有任一动作就给基本信息（iam-v1.md 8.3 的 `require_listed_resource`），页面按 `my_actions` 只显示授权页签和删除。知识库详情同理。
- 新建的幂等键用 `crypto.getRandomValues` 生成 32 位十六进制：`randomUUID` 只在 HTTPS 或 localhost 下可用，内网按 http 部署时取不到。
- 设置页签清空描述时提交空串，`null` 表示不改。

**表单与控件**

- `build/simpleForm.ts` 改名 `simpleShape.ts`：Windows 不分大小写，它的测试文件会和 `SimpleForm.test.ts` 撞名。
- 模板里的占位符标签用 StateField 按 `parseTemplate` 整份重算，不用 `MatchDecorator`：识别规则和后端共用一份，装饰和原子范围出自同一个字段，可以不挂视图测。
- 「没检索到时」换模式时整个替换 `no_hit_policy`（后端 `extra=forbid`，`allow_model` 不能带 `text`）；之前写的固定回复记在本地，换回来时恢复。
- 知识库：第一次选库时整份建出 `knowledge`，清空时置为 `null`。
- 开始节点的保留名 `query`、`files` 对两种类型都适用，和后端一致。
- 图上 `limits` 的问题挂在对应字段下：`useFieldIssue` 的 `nodeId` 可以为 `null`，字段根元素上的节点 id 写空串。
- 数字框在 change 时才发操作，一次提交只有一个操作。
- 只读只设在 `ElForm` 上：Element Plus 的 `useFormDisabled` 用 `??`，控件显式传 `false` 会盖过表单的禁用，所以控件为 `false` 时不往下传（`ModelTargetSelect`、`SpaceSelect` 同样处理）。
- `bounds.test.ts` 用 `?raw` 读 `docs/api/openapi.json` 核对上限，后端改了范围这个测试会失败。
- M2.1 只有表单，编排区 1280px 的最小宽度到 M2.2 有画布时再做。

**调试面板**

- 运行、步骤、节点的 `cancelled` 统一写「已停止」。
- `RUN_INPUT_INVALID` 后端没给字段名：按 `detail` 里出现的字段显示名匹配，几个都对得上时取最长的；对不上时写在运行按钮旁边。
- 字符串数组的输入用 `components/common/TagListInput`，前端先定最多 100 条、每条 1000 字（DSL 没定上限）。
- 历史列表里有没结束的运行、而且没在看某一次时，每 3 秒静默刷新一次；点开的历史运行用自己的事件流。

**SSE 客户端**

- 重连次数在收到任何字节（包括心跳 `: ping`）后清零：人工输入最长等 7 天，服务端暂停时只有心跳，只按事件清零的话流会提前以失败结束。
- 服务端的 `retry:` 作为退避起点，照样翻倍，封顶 30 秒；每次在算出的间隔上随机减去至多 20%，同时断开的页面错开重连。
- 200 但 Content-Type 不是 `text/event-stream`（如网关回了 HTML 页面）按 HTTP 错误处理，不重连。
- 空闲超时从发请求开始计，等响应头也算在内。

**留到以后**

- 智能体详情页的包约 490 kB（gzip 约 167 kB），主要是 CodeMirror 和 markdown-it，模板编辑器可以按需加载。
- 知识库页面的模型下拉还是完整列表，改成按使用权列出（同 `provideTargetCatalog`）。
- 后端的已知不足见 agent-v1.md 第 25.5 节。

## 15 M2.2 开工前定下的契约

**节点**

- `nodes/index.ts` 用 `import.meta.glob('./*/index.ts', { eager: true })` 登记全部节点目录：加一种节点只加目录。登记的先后按目录名，节点库的分组和顺序由节点库自己定。
- 卡片正文的 props 是 `NodeCardProps<T>`：`{ node, kind }`；正文只放摘要，没配的项不显示。
- 出口：外框只在出口恰好是一个 `out` 时自己画；多出口的节点（条件分支、问题分类，M2.3 起还有人工输入）由卡片正文按 `spec.outlets(config)` 的顺序每个出口放一个 `canvas/OutletRow.vue`（props `{ outletId }`，默认插槽是行里的文字），出口和「+」在行的右侧，行和出口天然对齐。卡片的单元测试把 `OutletRow` 换成替身。
- 面板正文的 props 是 `NodePanelProps<T>`：`{ graph, node, disabled }`，emits `{ apply: [op] }`。面板不直接调编辑器：修改一律 emit，画布交给编辑器；`disabled` 时不 emit。字段的问题用 `useFieldIssue(node.id, path)`。
- 简单表单的各段（`build/` 下的 `*Section.vue`）按 `nodeId` 改节点，智能体节点的面板复用它们。
- `nodes/nodes.test.ts` 按类型逐个断言登记项（里程碑、能用的类型、错误策略），卡片、面板的测试放在各节点目录里。

**画布**

- `WorkflowCanvas` 的 props：`graph`、`readonly`、`issues`、`limitBounds`；emits `apply`；插槽 `run({ nodeId })` 是配置面板「运行」页签的内容。只读查看历史版本只传 `graph` 和 `readonly`。
- 编排页签（`BuildTab`）用 `createRunBridge({ onAction })` 建一个桥并 provide（`canvas/runBridge.ts`）：
  - 调试面板挂载时 `register()` 登记「试跑」「从这里运行」的实现和能不能点，`setView()` 写画布上显示的运行；
  - 画布从 `useRunBridge()` 读节点状态（`CanvasRunView`：`runId`、`baseRunId`、按节点的 `{status, elapsedMs, errorCode}`，`status` 多一个 `reused`），右键菜单和面板头的两个动作调 `testNode()`、`runFrom()`；
  - `onAction` 由编排页签给：调试面板收起时先展开；
  - 没有桥（只读查看）时，画布不显示运行状态，也没有这两个动作。
- 「运行」页签的内容是 `debug/NodeRunTab.vue`（props `{ nodeId }`），运行从桥里取，节点是 `reused` 时取 `baseRunId` 那次的步骤。编排页签把它放进画布的 `run` 插槽，画布只在桥的 `view` 里有这个节点时显示这个页签。
- 调试面板在有 `edit` 时一直挂载（收起用 `v-show`），桥上的登记不会因为收起而丢掉。

**接口**

- `getNodeRefs(agentId, nodeId)` → `{revision, refs: [{ref, type, source}]}`；`getRunVariables(runId)` → `{sys, conv, nodes}`，每项 `{name, type, value, truncated}`（agent-v1.md 第 17 节）。
- 调试运行的 400 是 `DebugRunProblem`：`RUN_INPUT_INVALID` 带 `field`（开始节点的字段名，单节点试跑时是 `node_inputs` 的键），表单把错误显示在这个字段下。新增的错误码：`DEBUG_NODE_INVALID`、`AGENT_NODE_NOT_FOUND`。
- 单节点试跑弹窗先填的值，取当前调试会话里最近一次已结束的运行的变量池；`truncated` 为真的值不填。

## 16 实现时定下的细节（M2.2）

**节点的卡片与面板**

- 面板的根是 `<ElForm :key="node.id" label-position="top" :disabled>`，配置面板容器不再包 `ElForm`；控件没有自己的 `disabled`，跟随所在的表单。节点缺 `config` 时，按各节点目录 `defaults.ts` 里的默认配置显示。
- 卡片取节点名：画布调 `provideCardGraph(() => graph)`（`controls/cardGraph.ts`），卡片调 `useCardGraph()`；没有画布时退回草稿编辑器的图。
- 知识库名：`controls/kbNames.ts` 全应用一份缓存。同一轮里各卡片要的 id 合并去重后逐个并行 GET（没有按 id 批量取的接口）；被拒的记为空、不再查，网络失败不缓存。取不到名字时显示 ID。
- 问题定位到折叠起来的字段：`focusFieldIn(root, nodeId, path)` 给字段外层的每个折叠面板派发 `field-expand`，折叠面板自己展开，下一个 tick 再滚动、聚焦；返回 false 时问题留在面板顶部。
- 智能体面板分组：模型、提示词（系统提示词、用户消息、资料）、知识库、对话（只有对话型）、高级（智能体自己的上限）。它复用简单表单的 `PromptSection`、`KnowledgeSection`、`AdvancedSection`，这几段改成按 `nodeId` 改节点。
- 「资料」只列上游知识检索节点的 `result`，比第 4.4 节写的「只列 array[object]」严：后端对 `citations` 等其他 array[object] 报 `REF_TYPE_MISMATCH`。`VariablePicker` 为此加了可选的 `accept` 筛选。
- 大模型：输出格式切到 JSON 时，字段先用之前声明过的，切回文本再切回来字段还在；这一项的问题路径是 `/config/response_format`。模型下拉不按 JSON 能力过滤（`ModelTargetSelect` 只收一种能力），能力不符时由校验把问题报在模型字段下。
- 结束：每行是输出名（掩码同字段名，重名就地标出）和取值；只剩一行时不能删；新加的行叫 `output_N`，取值为空。
- 条件分支、问题分类的新 id 是 `case_N`、`class_N`。N 取已有 id 和这个节点出线的 `source_handle` 里同前缀的最大序号加 1，删掉的号不再用（`nodes/if_else/outletIds.ts`）。
- 删掉一个条件或类别时，从它的出口连出的线在同一个操作里一并删掉，可撤销。
- `ConditionEditor`：增删行改 `items`；换左边或运算符时整行替换，运算符还适用就保留，否则换成这个类型的第一个，右边的类型变了就清空；改右边只改 `right`；「且 / 或」改 `logic`，有两行以上才出现。
- `ValueOrRefInput`：常量只支持文本、数字、布尔、文本列表，其他类型只能选变量；清空常量时为 null。
- 变量赋值：换到非数组变量时「追加」改成「设为」；值的类型变了就清空；选「清空」时去掉值。
- 数量下限靠禁用删除按钮：条件至少 1 个，条件行至少 1 行，类别至少 2 个，赋值至少 1 行，参数至少 1 个（`FieldDeclEditor` 的 `min`）。
- 条件摘要写「节点名 / 变量名」，过长时省略，悬停看全文。

**画布**

- `WorkflowCanvas` 在第 15 节的 props、emits、插槽之外，还 expose 了 `focusField`、`arrange`、`toggleSettings`、`closePanel`、`settingsOpen`、`panelOpen`。
- 画布可选注入草稿编辑器（`DRAFT_EDITOR_KEY`），撤销重做的快捷键和 staleFields 靠它；没有编辑器时（如版本的查看弹窗）快捷键不起作用。测试另有两个注入点：`NODE_REGISTRY_KEY`、`CANVAS_INTERACTION_KEY`。
- Vue Flow 的接法：
  - 受控模式：选中状态和拖动中的位置都在本地，拖动结束才发一次 `nodes.move`；
  - 节点按 `#node-<type>` 插槽渲染：`nodeTypes` 要求组件的 props 覆盖 `NodeProps`，`NodeFrame` 满足不了；
  - `isValidConnection` 对已有的线也会跑一遍，带 id 的线一律放行；
  - 关掉 `deleteKeyCode`，Delete、Backspace 由画布自己处理，只在画布区内生效，焦点在配置面板里时不删；
  - 保留 Vue Flow 的署名：官方只允许 Pro 订阅隐藏。
- NodeSpec 没有尺寸字段：排版和新节点的落点用 Vue Flow 量到的尺寸，量不到时按 240×80 算。
- 布局：
  - 配置面板宽 400px：面板里的条件编辑器、字段声明在 360px 下排不开；
  - 窗口窄于 1440px 时，配置面板和调试面板只开一个，开一个就收起另一个；环境里没有 `matchMedia` 时按宽屏算；
  - 编排页签最小宽 1280px，更窄时整页横向滚动；画布模式下主区不滚动。
- 表单和画布的切换：
  - 去画布立即切；回表单前先 `flush()`，存不上就留在画布（本地的图可能已经不是简单形状）；
  - 切换不持久化，重新进入时是表单；
  - 表单表达不了的图（`shape = custom`）直接显示画布，M2.1 的「自定义形状」提示去掉了。
- 工具栏：撤销、重做是图标按钮，悬停显示「撤销 Ctrl+Z」；只读画布只有「流程设置」。
- 节点操作：
  - 「复制」不给全图唯一的节点（开始、结束这类）和容器；
  - 开始节点不能删，没有「试跑」，但有「从这里运行」；
  - 从「+」、节点库或复制新建的节点，自动选中并打开面板；
  - 试跑后自动切到「运行」页签，只在新的运行视图里恰好只有这一个节点时才切，完整运行和历史运行都不切。
- 会话变量：不提供文件类型；重名就地标红；换类型时，默认值不合新类型就清掉。
- 删掉条件、类别时一并删线（见上）的做法：在 `dsl/graph.ts` 应用节点配置的同一步，删掉失效出口的出线，一次操作、一条历史。节点选了「走失败分支」时，`error` 出口的线保留；没登记的类型不处理。
- 撤销历史的合并只靠 1 秒的停顿断开；失焦时结束合并要草稿编辑器加接口，没做。
- 容器（M2.4）做好后，在 `WorkflowCanvas.vue` 的 `#node-<type>` 插槽里接上 `ContainerNode`；现在所有类型都画成 `NodeFrame`。

**调试联动**

- 变量面板是调试面板顶栏的第三个切换，在「新会话」和「历史」之间，显示会话里最近一次运行的变量池；运行结束、暂停时拉一次。
- 「运行」页签竖着逐条列步骤（配置面板窄，不用表格）。步骤是批量写的，接口比画布落后时每秒重拉，最多 5 次。
- 沿用的节点：这次没跑、不在选中节点下游（按当前草稿算）、在基准链上成功或跳过的节点。连着「从这里往下跑」时顺着 `base_run_id` 往前找，最近一个有它步骤的运行说了算（同一运行里取最后一步），最多往前 10 层；近的一层还没拉到时先不画更早的，免得画出来又被换掉。`CanvasNodeRun.sourceRunId` 是步骤所在的运行，「运行」页签按它取步骤。
- 「从这里运行」的基准是当前会话最近一次已结束的运行，不算单节点试跑和已中断的运行（后端不接受）。试跑弹窗先填的值取最近一次已结束的运行（单节点试跑也算），截断、为空、类型对不上的不填。
- 画布发起的运行也列在会话里：对话型在问题的位置写方式（单节点「X」、从「X」开始），任务型写在结果开头；重试按原方式重发。
- `BASE_RUN_INCOMPATIBLE`：确认框写错误码文案和 `detail`，附「完整运行」，用会话里最近一次完整运行的输入。
- 试跑弹窗：文本、数字空着不发（后端当 null），开关总是发；`GRAPH_INVALID`、`DEBUG_NODE_INVALID`、`AGENT_NODE_NOT_FOUND` 提示后关闭弹窗；`RUN_INPUT_INVALID` 的 `field` 不在表单里时写在按钮旁边。开始节点上没有「试跑」。

**版本**

- 对比的旧一侧是历史版本，新一侧是编辑器里的草稿：含没保存的修改，不先 `flush()`；取不到时调 `getDraft`。弹窗标题「草稿相对 v3 的改动」。
- 比较规则：
  - 缺项和 null 算同一个值；
  - 一侧是对象或数组、另一侧不是时，这一处整个算一项；
  - 不比 `dsl_version`、`kind`；
  - 会话变量按名字对齐，先后不比（后端的 `graph_hash` 也按名字排序）；
  - 运行上限的路径从整张图算起（`/limits/timeout_seconds`），和问题的 `path` 一致；
  - 重复的连线只算一条。
- 显示：
  - 节点组在前（新增、修改的按新图先后，删除的放最后），之后是连线、会话变量、运行上限；
  - 节点组头部是「新增 / 删除 / 修改」标签（绿、红、橙）、节点名和灰色的节点 id；
  - 连线写成「源 → 目标」，出口不是 `out` 时写成「源（出口名）→ 目标」；
  - 字符串原样显示（空串写 `""`），没有值写「—」，其余按格式化的 JSON；两侧写出来一样时（如 `"1"` 和 `1`）都按 JSON 写；超过 200 个字符折叠。
- 行操作的顺序：查看、对比、回滚、覆盖草稿。查看弹窗每次打开都回到「表单」，自定义形状直接是画布；从查看弹窗点「对比」，对比弹窗盖在上面。

**已知不足，留到以后**

- 模板编辑器里的变量选择浮层还是常驻的（`persistent`），`VariableSelect` 已经改成用时才挂载。
- 智能体节点的面板复用 `views/agents/build/` 下的几段，`workflow/` 反过来依赖了 `views/`。
- 模型下拉只能按一种能力过滤，要「满足其一」时还做不到（见上「大模型」一条）。
- 单节点试跑、从这里往下跑还不支持容器里的节点（M2.4）。
- 画布的样式、署名位置、面板宽度只在 jsdom 里测过，拖动、框选、缩放没有自动化测试，要在浏览器里人工过一遍。

## 17 M2.3 开工前定下的契约

**节点**

- 三种节点的目录已经登记：卡片只有一行摘要，面板是空表单，由 FT1 填完整。默认配置同后端（agent-v1.md 第 26 节）：工具没选绑定；人工输入没有按钮，发布时报 `FIELD_REQUIRED`；HTTP 请求是 GET、超时 10000 毫秒（`HTTP_TIMEOUT_DEFAULT_MS`），人工输入等 30 分钟（`HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES`）。
- 节点的输出、出口只看配置（`dsl/nodeIo.ts`），`NodeContext` 不加工具的缓存：
  - 工具节点的输出是 `text`、`json` 加配置里的 `output_fields`；
  - 人工输入的出口是各按钮的 `id` 加 `timeout`，输出是有名字的字段加 `action`；
  - HTTP 请求的输出固定四个。
- `output_fields` 由工具面板在选操作、点「刷新输出」时按操作的 `output_schema` 算出来写进配置，规则同后端的 `tool_outputs.py`。前端的实现放在 `workflow/nodes/tool/outputFields.ts`，测试读 `docs/api/dsl-fixtures/tool-output-fields.json`，和后端共用样例。发布校验报 `TOOL_OUTPUTS_CHANGED` 时，问题定位到 `/config/output_fields`，也就是「刷新输出」所在的那一行。
- 工具节点的参数按操作的 `input_schema` 顶层属性逐个生成 `ValueOrRefInput`；操作的结构从绑定的接口取（`GET /agents/{id}/tool-bindings` 的操作，或 toolhub-v1.md 9.2 的目录接口），不进画布的数据。

**接口**

- `api/toolBindings.ts`：
  - `listUsableTools(query)`：`GET /tools?action=use`，只要登录，返回 `ToolUsableItem`：名称、类型、状态、凭据方式（`shared`、`per_binding`）、认证方式和请求头名（自带凭据时按它出输入框）、操作数、`my_actions`；不含服务地址和凭据提示；
  - `listToolOperations(toolId)`：可以绑的操作，每项带输入输出结构、是否有副作用、`timeout_ms`；
  - 绑定：`listToolBindings`、`createToolBinding(agentId, body, idempotencyKey)`、`updateToolBinding(agentId, {id, etag}, body)`、`deleteToolBinding`；列表项的操作带 `function_name`、`available` 和 `unavailable_code`；
  - HTTP 凭据：`listHttpCredentials`、`createHttpCredential`、`updateHttpCredential`、`deleteHttpCredential`，列表只有脱敏提示；
  - `checkHttpTarget(agentId, {url, credential_id})`：返回 `{allowed, code}`。
- `api/agentRuns.ts` 加 `submitConfirmations(runId, decisions)`、`submitHumanInput(runId, body)`，都返回 `{pending}`：剩下的待处理项，为空表示都处理完了、运行已经恢复。
- 暂停期间 SSE 连接保持；空闲 10 分钟服务端关闭，客户端带 `Last-Event-ID` 重连（`chat-ui` 的 `sse/stream.ts` 已经支持）。恢复后的事件接着从同一个流来。

**待处理项与工具调用**

- 事件归并（`chat-ui` 的 `run/reducer.ts`）已经把 `tool.confirm_required`、`human_input.required` 按 `item_id` 并入 `pending`。提交后用接口返回的 `pending` 替换本地的；重放事件时，已经处理过的项靠 `GET /runs/{id}` 的 `pending` 去掉。
- `tool.call`、`tool.result` 现在是空操作，由 FT2 记到对应节点的工具调用上：按 `call_id` 配对，`NodeRunState` 加 `toolCalls`。
- 历史运行的工具调用从步骤详情取，结构见 agent-v1.md 第 26 节「步骤详情里的工具调用」。

**文件归属**（替换 10.3 的第三批）

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| 骨架（主控） | `dsl/types.ts`、`dsl/nodeIo.ts`、`nodes/registry.ts`（`CURRENT_MILESTONE`）、三个节点目录的占位、`api/toolBindings.ts`、`api/agentRuns.ts` 的新接口、`locales/agentIssues/` 的新问题码 | 契约 |
| FT1 节点与绑定 | `workflow/nodes/{tool,human_input,http_request}/`；智能体节点和简单表单里的「工具」：新建 `views/agents/build/ToolsSection.vue`，接进 `SimpleForm.vue` 和 `workflow/nodes/agent/` 的面板；新建 `views/agents/bindings/`（绑定弹窗、HTTP 凭据弹窗、它们的 composable）；`locales/agentNodes/`、新建 `locales/agentTools/` | 三种节点的卡片和面板、工具绑定、HTTP 凭据 |
| FT2 待处理项 | `views/agents/debug/pending/`（新建）、`debug/` 里接入卡片的地方（`ChatDebug.vue`、`TaskDebug.vue`、`useDebugSession.ts`）、`StepDetail.vue` 的工具调用、`chat-ui` 的 `run/reducer.ts` 与 `run/types.ts` 的工具调用、`locales/agentRuns/` | 确认卡片、人工输入表单、刷新后重画、步骤里的工具调用 |
| B4 工具管理 | toolhub-v1.md 12.6 | 工具列表、注册、详情、白名单 |

- `router/routes.ts`、`router/menu.ts` 是共享文件：B4 在报告里写要加的路由和菜单，由主控合并。审计动作归 B4（toolhub-v1.md 12.6）。
- 绑定和 HTTP 凭据接口的错误码文案归 `locales/tools/` 的 `errors:`（toolhub-v1.md 12.6），由 B4 写；FT1 按错误码取文案，没有的退回接口给的说明。

## 18 M2.3 实现时定下的细节

### 18.1 事件归并（`chat-ui` 的 `run/pending.ts`、`run/toolCalls.ts`）

- **工具调用**按 `call_id` 配对，记在节点的 `toolCalls` 上：
  - 和先后无关：`tool.result` 先到也记下，`tool.call` 后到时补上操作和参数，状态不回退；重复的事件只算一次；
  - 本地状态比接口多三种：`pending`（待确认）、`cancelled`（已停止）、`skipped`（未执行）。节点暂停时，还没有结果的调用变成 `pending`；节点或运行结束时，等确认的记为 `skipped`，还在跑的记为 `cancelled`；
  - 恢复时同一 `step_id` 的 `node.start` 让节点回到运行中，这一步的调用保留；重试、循环的下一轮从头记。
- **待处理项**：
  - 有待处理项时运行是暂停；之后来了别的事件就算已经恢复，运行回到运行中，这一批清掉；运行到了终态以后，再来的待处理项不会让它回到暂停；
  - `RunState` 多三项：`seenItems`（流里到过的）、`handledItems`（处理过的，重放时不再加回来）、`serverItems`（接口给的那一批）；
  - 两个动作（不是事件）：`replacePending(state, items)` 以接口给的为准，列表为空时不处理，比流旧的结果不用；`dismissPending(state, itemId)` 去掉一项并记为处理过的。提交成功后先 `dismissPending`，再用响应里的 `pending` 调 `replacePending`。

### 18.2 确认卡片与人工输入表单（`views/agents/debug/pending/`）

- **确认卡片**：
  - 显示「工具名 / 操作」：工具名取 `tool_name`（工具的显示名），为空时只显示操作；操作取 `title`，为空时用 `operation`，后面跟等宽的操作名；参数是格式化的 JSON，不截断，看不见的字符写成标出来的转义；
  - 有副作用时，「有副作用」标签紧贴「拒绝」「执行」按钮，「执行」用 danger 样式；不另弹二次确认框，提交时只带这一项。
- **人工输入表单**：
  - 标题为空时用节点名；`content` 按 Markdown 渲染，原始 HTML 当文本显示；
  - 字段复用调试表单的 `InputFields`，默认值取接口给的 `default`；空着的字段不提交，由服务端取默认值或报必填；
  - 按钮按 `actions` 的顺序和样式排；`HUMAN_INPUT_INVALID` 带 `field` 时错误标在那个字段下，否则显示在表单顶部。
- **共同的**：
  - 倒计时「剩余 9:05」「剩余 1:02:03」，一天以上「剩余 2 天 3 小时」，悬停显示截止时间；到点后显示「已超时」，按钮不可点；
  - 409（`PENDING_ITEM_NOT_FOUND`、`RUN_NOT_PAUSED`、`RUN_ALREADY_ENDED`）时卡片改成「已处理」，去掉按钮，再取一次 `GET /runs/{id}`；「已处理」的卡片留到换一轮，自己提交成功的直接去掉；其他错误按错误码提示；
  - 多项逐项列出、逐项处理，有一项在提交时，其余卡片的按钮先锁住。
- **位置**：对话型接在最后一轮回答后面，任务型在结果区上方，历史运行里一样。
- **刷新以后**：页面刷新照 5.4 开新会话，不自动回到暂停的运行；从「历史」点开那次运行时，卡片按 `GET /runs/{id}` 的 `pending` 画，同时重新订阅事件流，重放带回来的已处理项以接口为准去掉。「重新连接」后再同步一次。

### 18.3 步骤里的工具调用

- 智能体节点读 `detail.tool_calls`，工具节点读 `detail.tool_call`，HTTP 请求节点读 `detail.http`。智能体、工具、HTTP 请求的步骤一展开就取一次详情（工具调用只在 `detail` 里），取不到不提示；「完整内容」复用这次的结果。
- 每项显示函数名（工具节点用操作名）、状态、耗时、参数、结果或错误；确认被拒、待确认、未执行的不显示耗时。
- 步骤已经结束，或运行已经结束（运行详情按运行的状态传 `runEnded`），这时 `pending` 的调用显示成「未执行」。
- 画布「运行」页签：节点还在跑或停着时，最后一步的工具调用用事件流归并出的（`CanvasNodeRun.toolCalls`），不取详情。

### 18.4 工具类问题的文案（`workflow/editor/issues.ts`）

- 同一个问题码参数不齐时用基础句，齐了用 `agentIssues.detailed.<CODE>`；空串和 null 一样算没给。
- `TOOL_OPERATION_NOT_FOUND`、`TOOL_OPERATION_PENDING_REVIEW`、`TOOL_OPERATION_REMOVED`：报在智能体节点上时按绑定整体查，`operation` 是空串，用基础句（「工具操作不存在」）；报在工具节点上时带操作名（「工具操作不存在：search」）。
- `TOOL_FUNCTIONS_TOO_MANY` 写出实际个数和上限（`{count}`、`{max}`）。

### 18.5 三种节点的面板、工具绑定与 HTTP 凭据（`workflow/nodes/{tool,human_input,http_request}/`、`views/agents/bindings/`）

- **接入**：`AgentWorkspace` 调一次 `provideAgentTools`，一个智能体的绑定和凭据只拉一份，简单模式的「工具」一节（知识库和输入字段之间）、智能体节点的「工具」一组（知识库后面）、节点面板和弹窗共用；没有这份上下文时这一组不显示。绑了工具时模型选择按 `capability="tool_call"` 过滤。
- **工具节点**：
  - 卡片显示「工具名 / 操作名」，同一个工具绑了两次时工具名后带别名；
  - 停用的绑定、不可用的操作带状态标签，不能选；参数按 `input_schema` 逐个生成，必填的标星；清空参数就删掉这个键，不写常量 null；
  - 换绑定、换操作是一次改整份配置的操作，参数、超时、输出跟着清空或重算；「刷新输出」先重拉绑定，再按操作现在的输出结构算，没变就不改；本地算出来和配置对不上时就地标 `TOOL_OUTPUTS_CHANGED`。
- **人工输入**：
  - 表单字段没用 `FieldDeclEditor`（它的默认值只收常量），另写 `HumanInputFields`，列和样式照搬；
  - 按钮 id 自动取 `action_N`，不显示，它的问题（保留名、重复）显示在这个按钮的名称下；只剩一个按钮时删除不可点；不能排序；
  - 卡片按出口顺序每个按钮一行，最后一行「超时」。
- **HTTP 请求**：地址的协议、主机或端口里有占位符时就地标红；地址失焦、换凭据时做目标检查（`useTargetCheck.ts`）：
  - 只提示不放行的，不显示「已放行」；查询失败不提示（发布校验会再查）；只读或没有 edit 时不查；同一个地址加凭据只查一次；
  - 发的是地址模板原样（只去掉首尾空白），写死的部分由后端截；为空、超过 2048 字、占位符在协议主机端口里时不查；
  - 凭据不存在、凭据的源对不上显示在「认证」下，其余显示在地址下。
- **工具绑定**：
  - 选工具按 `status=enabled` 拉，搜索词截到 128 字；有副作用的操作标「有副作用」「需确认」；别名保存后不能改；`per_binding` 的工具编辑时只显示凭据的脱敏提示，点「更换凭据」才重填；更新时不换凭据就不带 `config_override`；
  - 列表每行的「需确认」按操作的 `requires_confirmation` 算：全部要确认是「需确认」，部分要确认是「部分需确认」；
  - 停用、吊销、已删除的绑定没勾的不能勾，已勾的仍可取消（设计原写「勾选框不可用」，那样就没法把它从 `tool_binding_ids` 里去掉）；`tool_binding_ids` 重复的、列表里没有的各占一行，问题按下标对上；
  - 删除绑定成功后，从当前节点的 `tool_binding_ids` 里一并去掉；列表没拉成功时不显示「暂无工具」。
- **HTTP 凭据**：类型和请求头名创建后显示但不可改；每次打开都重拉列表；编辑时目标源（按规范化后的写法比）改了，密钥字段出现并且必填，服务端仍返回 `CREDENTIAL_SECRET_REQUIRED` 时错误挂在密钥字段下；名称和目标源都没改时「保存」不可点。

## 19 M2.4 开工前定下的契约

后端的契约见 agent-v1.md 第 28 节，字段名照用。

**节点与推导**

- 四种节点的出口、输出写进 `dsl/nodeIo.ts`（骨架），规则同后端：
  - 迭代、循环的出口是 `body`、`out`，聚合、子流程是 `out`；
  - 迭代的输出 `output`、聚合各组的输出，类型跟着引用走，`nodeOutputs` 记 `null`；
  - 循环的输出是各循环变量加 `iterations`；子流程的输出就是 `output_fields`；
  - 子流程支持错误策略。
- `nodeIo.ts` 另有三个纯函数，对应后端规格的三个钩子：
  - `derivedOutputs(node, typeOf)`：结束、迭代、聚合按引用算出的输出类型；
  - `containerVariables(node, typeOf)`：迭代的 `item`、`index`，循环的 `index` 和各循环变量；
  - `bodyRefSites(node)`：迭代的 `output`，循环的 `break_condition`、`updates[].value`。
- `dsl/scope.ts` 由 FX1 改：
  - 推导类型按需求值、记下来复用；
  - 容器内的节点多一组容器变量，上游并上容器在主图里的上游，但不含容器自己；
  - 新加 `bodyVariables(graph, containerId)`，给迭代的「收集哪个输出」、循环的结束条件和「每轮后更新」列候选。
  - 规则见 agent-v1.md 28.1「作用域」，样例见 `docs/api/dsl-fixtures/`（R5a 补）。
- 节点库按 `allowInContainer` 过滤：开始、结束、回复、人工输入、迭代、循环不能放进容器（4.9）。

**接口**

- `api/agents.ts` 加 `getAgentIo(agentId)`：`GET /agents/{id}/io-schema`，返回 `AgentIoOut`，没有当前版本时 409 `AGENT_NOT_PUBLISHED`。
- 子流程、智能体工具选目标用 `GET /agents?action=use&published=true`，已有的列表接口。
- 子流程面板选目标、点「刷新」时按 io-schema 写 `inputs` 和 `output_fields`：
  - 任务型目标按它的 `inputs` 逐个生成 `ValueOrRefInput`，必填的标出来；
  - 对话型目标只有「用户问题」；
  - 发布校验报 `SUBFLOW_OUTPUTS_CHANGED` 时，问题定位到 `/config/output_fields`，也就是「刷新」那一行。

**运行状态**

- `node.start`、`node.end` 多了 `parent_step_id`、`iteration_index`、`iteration_total`：
  - 事件归并（`chat-ui` 的 `run/reducer.ts`）给容器内的节点记下最近一轮的序号和总数；
  - 并行迭代时，有一轮还在跑就显示运行中，都结束了才按最后一轮的状态显示。agent-v1.md 25.5 记下的这条不足在这里补上。
- 卡片显示「第 n / 总数 轮」，循环没有总数，只写「第 n 轮」，n 是 `iteration_index + 1`。
- 步骤表（`RunStepsTable.vue`）：
  - 容器内的步骤按 `parent_step_id` 缩进在容器的步骤下面，写「第 n 轮」；
  - `attempt` 大于 1 的写「第 n 次」。
- 错误策略处理过的节点，`node.end` 的 status 是 `failed`，但运行接着跑。卡片照样显示失败；步骤详情按 `detail.error_handling` 写「已按默认值继续」「已走失败分支」。
- 智能体工具的调用：`tool.call` 的 `binding_id`、`operation` 为 null，带 `agent_id`；`tool.result` 带 `child_run_id`。`ToolCallState` 加 `agentId`、`childRunId`（骨架）。工具调用列表显示目标智能体的名称，点开跳到子运行的详情。
- 子流程节点的步骤详情有 `detail.child_run_id`，同样能打开子运行的详情。子运行的步骤属于子运行，不并进父运行的步骤表。
- 运行错误码多一个 `PAUSE_UNSUPPORTED`，文案进 `locales/agentRuns/`（骨架）。

**文件归属**（替换 10.3 的第四批）

| 代号 | 文件 | 产出 |
| --- | --- | --- |
| 骨架（主控） | `dsl/types.ts`（新类型）、`dsl/nodeIo.ts`、`nodes/registry.ts`（`CURRENT_MILESTONE`）、`api/agents.ts` 的 `getAgentIo`、`chat-ui` 的 `ToolCallState` 和 `toolCalls.ts` 里新加的两项、`locales/agentIssues/` 的新问题码、`locales/agentRuns/` 的新错误码 | 契约 |
| FX1 容器 | `workflow/canvas/ContainerNode.vue`（新）以及画布里容器要改的地方（`mapping.ts`、`WorkflowCanvas.vue`、`palette.ts`、`insert.ts`、`layout.ts`、`AddNodeMenu.vue`）；`workflow/nodes/{iteration,loop}/`（新）；`dsl/scope.ts`、`dsl/structure.ts` 里容器的部分；`chat-ui` 的 `run/reducer.ts`、`run/types.ts` 里每轮的状态；`canvas/runBridge.ts`、`NodeRunBadge.vue`；`views/agents/debug/` 里的 `RunStepsTable.vue`、`canvasView.ts` | 容器、迭代和循环的面板、每轮的状态、步骤表的缩进和次数 |
| FX2 其他 | `workflow/nodes/{aggregator,subflow}/`（新）；`workflow/controls/ErrorPolicyFields.vue`（新），接进 `canvas/Inspector.vue`；智能体工具：`workflow/nodes/agent/` 的面板、`views/agents/build/` 里新建 `AgentToolsSection.vue` 并接进 `SimpleForm.vue`；`views/agents/debug/` 里的 `ToolCallList.vue`、`StepDetail.vue`；`locales/agentNodes/` | 聚合、子流程、错误策略、智能体工具 |

- 「走失败分支」改回别的选项时，连在 `error` 出口上的线由 `ErrorPolicyFields` 一并删掉：改配置和删线放在同一个 `GraphOp` 里，撤销时一起恢复。
- 子流程和智能体工具共用目标的选择器和 io-schema 的缓存，都放在 `workflow/nodes/subflow/` 下，智能体工具从那里导入。

## 20 M2.4 实现时定下的细节

### 20.1 容器、迭代与循环（`workflow/canvas/ContainerNode.vue`、`dsl/{scope,derived,structure,connect}.ts`、`workflow/nodes/{iteration,loop}/`、`controls/variableScope.ts`）

- **作用域**：
  - 规则逐条照后端的 `GraphScope`；推导类型拆到 `dsl/derived.ts`，按（类型、节点）记下来复用，成环时为 null；
  - 节点所在的容器：`parent_id` 要指向图里存在的迭代或循环，而且不是自己，否则按主图上的节点算；
  - `bodyVariables` = 容器能看到的 + 容器内各节点的输出（选了失败分支的带 `error_code`、`error_message`）+ 容器变量，各组按节点 id 排序；
  - 候选变量经 `controls/variableScope.ts` 注入：`VariableSelect`、`VariablePicker`、`ConditionEditor` 从 `useVariableScope()` 取，默认是节点自己的 `availableVariables`；容器面板里用 `<BodyScope>` 换成 `bodyVariables`。
- **本地检查**：
  - `structure.ts` 的 `placementIssue` 只报 `FIELD_INVALID`、`CONTAINER_NODE_FORBIDDEN`，同后端；
  - 连线（`connect.ts`）：`body` 只能连向这个容器里的节点，别的出口要求两端在同一个作用域。作用域按 `containerParents` 算，同后端：`parent_id` 指向非容器的节点按主图算，两端有不在图里的不报。
- **面板**：
  - 迭代：`items` 只列数组；并行数 1–10；收集的输出只列容器内直属节点的、不是数组的输出。
  - 循环：
    - 最多几轮 1–100；
    - 循环变量最多 10 个，`index`、`iterations` 和重名在本地标出；类型不含文件，改类型时初值清空；
    - 结束条件可加可删，候选用 `bodyVariables`；
    - 每轮后更新最多 10 条，取值的候选是容器内节点的输出和这个循环的容器变量，按循环变量的类型过滤；换了循环变量、类型不一样时清掉取值。
- **画布**：
  - 容器画成一块区域：
    - 默认 480×224，标题栏 48px；
    - 右下角拖动调整大小，最小 304×160，松手时写一次 `graph.layout`，撤销是一步；
    - 宽高写在 layout 里，没写时用默认值。
  - 出入口：入口在左边框，`out` 在右边框，`body` 在区域内的左上角。
  - 内部节点：
    - `parentId` 指向容器，不能拖出容器，layout 坐标相对容器；
    - `parent_id` 指向非容器的节点，画在主图上。
  - 往容器里加节点：
    - 主图上的节点不能拖进容器，只能用容器里的「+」，或者选中容器后用节点库加；
    - `body` 和容器内节点出口上的「+」，以及选中容器（或容器里的节点）时的节点库，只列能放进容器的类型；
    - 新节点写 `parent_id`；放不进去的位置 `insertAfterOp` 返回 null，什么都不建。
  - 自动整理时，内部节点在各自的容器里排；复制节点照抄 `parent_id`。
- **每轮的状态**（`chat-ui` 的 `run/rounds.ts`）：
  - `NodeRunState` 多一个可选的 `round`（`index`、`total`、`parentStepId`、还在跑的轮的步骤 id），主图上的节点没有这一项；
  - 有一轮还在跑时，节点显示运行中，序号取最近开始的那一轮。都结束了以后，状态、耗时、错误、序号都取最后结束的那一轮；第 19 节说的「最后一轮」指的就是这一轮；
  - 同一轮重试不重复计数；运行结束时还在跑的轮一并标为已停止；
  - 徽标写「第 n / 总数 轮」，循环写「第 n 轮」；
  - 按历史步骤画时规则相同，用 `ended_at` 判断哪一轮最后结束。步骤（`RunStepOut`）里没有 `iteration_total`，只写「第 n 轮」；要显示总数得在步骤里加这一项，留到以后。
- **步骤表**：按 `parent_step_id` 缩进，以及「第 n 轮」「第 n 次」，M2.2 已经有了（`runFormat.ts` 的 `orderSteps`），这次没改。
- **已知不足**：`chat-ui` 的工具调用按节点记，不分步骤，并行迭代里智能体或工具节点各轮的调用会混在一起。以后按 `step_id` 分开。

### 20.2 错误策略（`workflow/controls/{ErrorPolicyFields.vue,ErrorDefaultRow.vue,errorPolicy.ts}`，`dsl/graph.ts`）

- **新的 GraphOp `node.errorPolicy`**：`error_policy` 是节点的顶层字段，原有的操作改不了它。
  - `path` 指 `error_policy` 里的路径，为空时整份替换，值为 null 就是去掉；
  - 执行后调 `dropStaleOutletEdges`，所以「改策略」和「删 `error` 出口上的线」在同一个操作、同一条历史里，撤销时一起回来；
  - `opField` 返回 `/error_policy/...`，字段合并和问题的灰显照常。
- **在面板里的位置**：`Inspector.vue` 在节点面板后面放 `ErrorPolicyFields`，只对 `supportsErrorPolicy` 的节点出现。它自带 `ElForm`，只读时不发操作。简单表单不放错误策略。
- **取值规则**：
  - 终止运行又不重试时，`error_policy` 写 null；
  - 打开重试时取后端的默认值（2 次、1000 毫秒）；次数、间隔用数字框的 min/max 表达，清空回默认值；
  - 换到「输出默认值」时，`default_output` 沿用已有的，没有就是 `{}`；问题分类先填第一个类别；换走时去掉 `default_output`。
- **默认值的编辑**：按 `nodeOutputs` 逐项给常量。
  - 文本、数字、是否、文本列表用 `FieldDefaultInput`；
  - 对象和别的数组写 JSON，失焦时校验，不合法或类型不对就地标出，不发操作；
  - 问题分类的 `class_id` 从类别的下拉里选；
  - 留空就删掉这个键，等于 null；文件类的输出不列。

### 20.3 聚合、子流程与智能体工具（`workflow/nodes/{aggregator,subflow}/`，`workflow/nodes/agent/`，`views/agents/build/AgentToolsSection.vue`）

- **聚合**：
  - 1–10 组；组名用掩码，就地查重名；
  - 引用一行一个 `VariableSelect`，清除即删，末尾留一个空的选择框用来追加，最多 10 个；
  - 候选：第一个引用定类型，后面的只列同类型；「全部收集」不列数组和推不出类型的变量；类型对不上的已选项照样显示，标红。
- **子流程**：
  - 选目标：`listAgents({ action: 'use', published: true })` 远程搜，打开下拉时才发请求，不列正在编辑的智能体；选择框旁显示对话型、任务型；
  - 选中后先取 `getAgentIo`，取回来再用一个操作写整份配置：`inputs` 清空，`output_fields` 按目标写；
  - 输入：任务型逐个 `ValueOrRefInput`，必填的标星；对话型只有「用户问题」（`query`）；目标已经没有的旧输入只能删；
  - 「刷新」重取 io-schema，按目标的当前版本重写输出，并去掉目标已经没有的输入；
  - 缓存的 io 和 `output_fields` 对不上时，就地在 `/config/output_fields` 标 `SUBFLOW_OUTPUTS_CHANGED`；
  - 取 io-schema 被拒时按状态码在 `/config/agent_id` 标：404 `SUBFLOW_NOT_FOUND`、403 `SUBFLOW_NOT_USABLE`、409 `SUBFLOW_NOT_PUBLISHED`；网络错误和 5xx 只弹提示，不改配置，也不缓存。
- **共用件**：`nodes/subflow/agentIo.ts` 缓存 io-schema 和智能体的名字，`AgentTargetSelect.vue` 是子流程和智能体工具共用的目标选择器。
- **智能体工具**：
  - 画布的智能体面板和简单表单里，「工具」后面另起一组「智能体工具」，不依赖工具绑定的上下文，只读查看版本时也显示；
  - 每项：目标（共用选择器）、函数名、说明。函数名 `maxlength` 32，掩码成小写、只留 a-z0-9_、字母开头、合并连续的 `__`；说明 `maxlength` 500，占位是目标的说明，没有说明时用名称；新加的一项函数名取 `agent_N`；
  - 最多 10 个；本地不查重名，格式和重名靠后端的问题码，用 `IssueFormItem` 挂在 `/config/agent_tools/<i>/…` 上；
  - 模型能力的判断改用 `agentModelCapability`：有工具或智能体工具就要 `tool_call`；
  - 卡片上的「工具 N」把智能体工具也算进去。

### 20.4 调试里的智能体工具、错误策略与子运行（`views/agents/debug/{ToolCallList,StepDetail,RunDetailDrawer,ChildRunLink}.vue`、`toolCalls.ts`）

- **工具调用列表**：智能体工具的调用显示目标智能体的名字，旁边是函数名，可以点「子运行」。名字取自 io-schema 的缓存，要 `use` 权限；取不到时显示函数名，再不行显示 ID。
- **步骤详情**：
  - 错误旁边标「已按默认值继续」「已走失败分支」（`detail.error_handling`）；
  - 子流程的步骤可以打开 `child_run_id`；
  - 子流程的步骤，以及支持错误策略的节点失败时，也会取一次步骤详情。
- **子运行**：用 `RunDetailDrawer` 在当前抽屉上再叠一层，不替换。标题是目标智能体的名字加开始时间；步骤留在子运行里，不并进父运行。在步骤表和画布的 `NodeRunTab` 里打开的方式一样。

## 附录 参考资料

- @xyflow/vue（Vue Flow v2）：
  - [首页与当前版本](https://vueflow.dev)；
  - [v1 到 v2 的迁移指南](https://vueflow.dev/learn/troubleshooting/migrate-to-v2)：包名、`Background`、`Controls`、`MiniMap` 从主包导出、受控模式、不可变更新、`parentId`、`isValidConnection` 的新签名；
  - [自定义节点](https://vueflow.dev/learn/customization/custom-nodes)；
  - [Handle](https://vueflow.dev/learn/customization/handles)：多个出口、`updateNodeInternals`、隐藏出口不能用 `display: none`；
  - [子流程](https://vueflow.dev/learn/layouting/sub-flows)：`parentId`、`extent: 'parent'`、父节点要排在子节点前面；
  - [isValidConnection](https://vueflow.dev/api-reference/types/is-valid-connection)；
  - [useVueFlow](https://vueflow.dev/api-reference/composables/use-vue-flow)；
  - [VueFlow 组件的属性和事件](https://vueflow.dev/api-reference/vue-flow)；
  - [性能](https://vueflow.dev/learn/advanced/performance)：`shallowRef`、整体替换数组、`only-render-visible-elements`；
  - [测试](https://vueflow.dev/learn/advanced/testing)：jsdom 里要补的 API；
  - [示例列表](https://vueflow.dev/examples/)：撤销重做、自动布局示例是付费的 Pro 版，本文自己实现撤销重做，布局用 dagre。
- npm（2026-12-22 用 `pnpm view` 核对）：
  - `@xyflow/vue` 2.1.0：MIT，peer `vue ^3.5.27`、`@vue/reactivity ^3.5.27`，依赖 `@vueuse/core ^14.3.0`、`@xyflow/system 1.0.2`；
  - `@dagrejs/dagre` 3.1.5：MIT；
  - `elkjs` 0.12.2：EPL-2.0 或 GPL-3.0；
  - `markdown-it` 15.2.0：MIT；
  - `@codemirror/view` 6.44.4、`@codemirror/state` 6.7.6、`@codemirror/autocomplete` 6.20.4、`@codemirror/commands` 6.11.2：MIT。
- [WHATWG HTML 标准：Server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html)：SSE 的解析规则、`Last-Event-ID`。
- 本仓库：
  - `frontend/apps/admin/src`：`router/`、`components/common`、`components/grant`、`components/model`、`composables`、`testing`、`views/knowledge`、`plugins/i18n.test.ts`；
  - `frontend/packages/api-client/src/http.ts`、`problem.ts`；
  - `frontend/packages/chat-ui`；
  - `frontend/eslint-suppressions.json`。
