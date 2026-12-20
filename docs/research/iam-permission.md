# 身份认证与权限模型 · 调研

| 项 | 内容 |
| --- | --- |
| 日期 | 2026-12-20 |
| 范围 | 登录与会话（从简）；权限模型（重点）；和权限有关的审计 |
| 依据 | 本仓库现状；Dify、RAGFlow、FastGPT、Open WebUI、MaxKB、LobeHub 的线上源码、文档和安全公告；NIST、OWASP、IETF、OpenID 的规范原文 |
| 关联 | [架构设计](../architecture.md) 第 7.1、8.2、12.2、12.3 节与 ADR-13 |

## 0. 结论

1. **认证从简**：管理员建账号，账号加密码登录，会话存在 Redis，浏览器只拿到一个 httpOnly Cookie。不做自助注册、双因素、OIDC 和找回密码，表结构给它们留好位置。
2. **权限分两层**，调研的六家产品都是这个结构：
   - 平台功能权限：角色打包一组权限码，管页面、菜单，以及「新建」这类不针对某个资源的按钮。
   - 资源权限：在某个知识库、智能体、工具或模型上，给某个人、某个部门或全员授「查看 / 使用 / 编辑 / 管理」之一。每个资源另有唯一的所有者，比「管理」多出转让和删除。资源权限决定列表里看得到什么，以及针对这个资源的按钮。
3. **四个层面各自的依据**：
   - 页面：权限码。
   - 按钮：全局按钮看权限码；资源按钮看接口在每条资源上返回的「我能做的动作」`my_actions`。
   - 组件和字段：后端不返回，前端不渲染。
   - 数据：后端在 SQL 里过滤，前端不参与。
4. **只有后端的判断算数**：前端隐藏只为体验。对外只暴露两个接口：`authorize()` 判断单次请求，`visible_filter()` 生成列表过滤条件。接口形状对齐 AuthZEN 1.0，以后换成 OpenFGA，调用方不用改。
5. **从漏洞里学**：六家公开的越权漏洞可以归成 12 类根因，每一类都对应平台的一条规则或一个自动化测试，见[第 2.3 节](#23-越权漏洞的共同根因)。
6. **审计**：
   - 每次授权变更都记下改前改后的值。
   - 被拒绝的访问也要记，单独开事务写，主事务回滚了也能留下。
   - `audit_log` 在数据库层面禁止修改和删除。
7. 有 5 个问题需要你来定，见[第 10 节](#10-待确认的问题)。

---

## 1. 先把概念讲清楚

### 1.1 一次授权判断由什么组成

任何权限系统最后都在回答一句话：**谁，要对哪个东西，做什么，行不行。**

| 要素 | 含义 | 平台里的例子 |
| --- | --- | --- |
| 主体 | 谁 | 张三；财务部；外部系统用的某个 API Key |
| 动作 | 做什么 | 查看、使用、编辑、发布、删除、授权 |
| 资源 | 对哪个东西 | 「产品手册」知识库；「售前助手」智能体 |
| 环境 | 附加条件，可选 | 时间、来源 IP、是否内网 |

OpenID 基金会 2026 年 1 月定稿的 [AuthZEN 授权 API 1.0](https://openid.net/specs/authorization-api-1_0.html) 用的就是这个形状：请求里放 `subject`、`action`、`resource`、`context`，返回 `decision: true/false`。平台的 `authorize()` 按这个形状写。

### 1.2 常见的几种权限模型

| 模型 | 怎么表达 | 例子 | 长处 | 短处 | 平台用不用 |
| --- | --- | --- | --- | --- | --- |
| ACL（访问控制列表） | 每个资源挂一张名单 | 知识库 A：张三可编辑，李四可查看 | 直观，能精确到单个资源 | 资源多了没法批量管，没有角色的概念 | 用，资源授权表就是它 |
| RBAC（基于角色） | 用户 → 角色 → 权限 | 搭建者可以新建知识库 | 好管理、好审计，适合页面和按钮 | 管不到「哪一个资源」。硬要管，就会冒出「财务知识库编辑者」这类角色，越加越多，叫角色爆炸 | 用，只管平台功能 |
| 资源级角色 | 角色挂在某个资源上 | 张三是知识库 A 的编辑者 | 兼有 RBAC 和 ACL 的长处，GitHub、Google Drive 都这么做 | 多一张表 | 用，「查看 / 使用 / 编辑 / 管理」就是资源级角色 |
| ReBAC（基于关系） | 权限由关系推导出来 | 文档的查看者 = 直接授权的人 + 所在文件夹的查看者 + 某群组的成员 | 多层文件夹、部门层级这类继承表达力强 | 要单独部署授权服务（OpenFGA、SpiceDB）；列表过滤要先取 ID 再查库 | 暂不用，接口先留好 |
| ABAC（基于属性） | 按属性计算 | 部门是财务，且在工作时间，且来自内网 | 最灵活 | 难理解、难测试、难审计 | 不用 |

OWASP 的[授权速查表](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)建议优先用 ABAC 或 ReBAC，理由是纯 RBAC「容易漏查角色」，还会出现角色爆炸。平台的做法是让 RBAC 只管平台功能，资源上的权限交给资源级角色，这样就避开了角色爆炸。等真出现多层继承的需求，再换成 ReBAC。

ReBAC 长什么样，可以看 OpenFGA 的 [Google Drive 示例模型](https://raw.githubusercontent.com/openfga/sample-stores/main/stores/gdrive/model.fga)：文档的 `can_read` 定义为「直接查看者，或所有者，或上级文件夹的查看者」；查看者可以是某个用户、`user:*`（所有人），或 `group#member`（某群组的成员）。

NIST 的 [RBAC 标准模型](https://csrc.nist.gov/projects/role-based-access-control/faqs)分四块：核心 RBAC、角色继承、静态职责分离（互斥的角色不能分给同一个人）、动态职责分离（同一会话里不能同时激活互斥角色）。等保要求的「三员分立」就属于静态职责分离。

### 1.3 和国内后台常见做法的对应

若依这一类后台的权限分三块：

- **菜单与按钮**：分目录、菜单、按钮三类，按钮带一个权限标识，形如 `system:user:add`。
- **角色**：在角色上勾选菜单和按钮。
- **数据范围**：角色上有个 `data_scope` 字段，取值为全部、自定义部门、本部门、本部门及以下、仅本人五档。一个人有多个角色时，各角色的范围取并集。（[说明一](https://www.cnblogs.com/liutiaotiao/p/14071484.html)、[说明二](https://hubu8.github.io/ruoyi%E6%A1%86%E6%9E%B6%E4%B9%8B%E6%95%B0%E6%8D%AE%E6%9D%83%E9%99%90)）

| 若依 | 平台 | 区别 |
| --- | --- | --- |
| 菜单、按钮权限标识 | 权限码，如 `iam.user.create` | 本质相同。命名用点号，和现有审计动作名 `model_hub.provider.create` 保持一致 |
| 角色上勾选菜单 | 角色到权限码的映射 | v1 先写死在代码里，见问题 1 |
| 数据范围 `data_scope` | 资源授权 | 若依按「数据属于哪个部门、由谁创建」粗粒度过滤；平台要按单个资源授权，比如财务部能用知识库 A，却不能用知识库 B |
| 改了数据权限要重新登录才生效 | 下一次请求就生效 | 若依把数据权限缓存在登录信息里；平台不把权限写进会话，见 3.9 |

---

## 2. 同类产品怎么做

各家要点来自它们的源码、文档和安全公告，查阅时间 2026-12-20。其中六条逐条核对过原文：Dify 的 GHSA-94wf 和 GHSA-6j8g、FastGPT 的授权上限、LobeHub 的授权表、Open WebUI 的 GHSA-v6qf 和 GHSA-xq59。

### 2.1 横向对比

| 项 | Dify | RAGFlow | FastGPT | Open WebUI | MaxKB | LobeHub |
| --- | --- | --- | --- | --- | --- | --- |
| 平台角色 | 每个工作区一人一个：owner、admin、editor、normal、dataset_operator | 超级管理员；团队内 owner、normal | 团队权限位，如建应用、建知识库；团队上的「管理」即团队管理员 | pending、user、admin，外加用户组上的功能开关 | 系统管理员、工作空间管理员、普通用户 | 工作区 owner、admin、member、viewer |
| 资源授权的对象 | 个人，只限知识库 | 团队 | 成员、群组、部门 | 用户、用户组、全员 | 用户 | 用户、全员 |
| 资源权限等级 | 可见范围三档，能做什么看角色 | 可见范围两档 | 读、写、管理，外加专属能力位 | read、write | 查看、管理、跟随角色 | view、use、edit；「管理」不进表 |
| 多条授权怎么合并 | — | — | 有个人授权只看个人的，否则取并集 | 并集 | 并集 | 个人授权只能在全员基线上提升 |
| 管理员能否看全部 | 社区版 admin 看不到别人「仅自己」的知识库 | 超管只在独立的管理端管账号 | 团队管理员不能，团队 owner 能 | 默认能，可以关 | 能 | 持有 `:all` 权限码的角色能 |
| 接口返回「我的权限」 | `permission_keys` | `operator_permission` | `permission` 对象 | `write_access` | 不返回，登录时下发全部权限串 | `canManage` 等 |
| 开源版能用的部分 | 知识库三档可见范围；没有审计 | 两档可见范围；没有审计 | 团队与权限、审计查看都在商业版 | 授权和审计都有，审计默认关 | 资源授权、审计查看在 X-Pack | 工作区权限和审计查询都是桩 |

两点观察：

- 六家都是「平台角色 + 资源授权」两层，和平台的方向一致，差别在资源授权的粒度和合并规则。
- 除 Open WebUI 外，按组授权、自定义角色、审计查看大多放在企业版、商业版或云版。企业平台要自己补的正是这一块。

### 2.2 各家要点

**Dify**（1.21.0；企业版文档 3.14.x）

- **角色**：每个工作区里一人一个角色，存在成员关系表上：owner、admin、editor、normal、dataset_operator（只管知识库）。后端把角色换算成权限点下发，前端只认权限点。
- **资源**：社区版只有知识库能单独控制，可见范围三档：仅自己、全员、部分成员，名单只能放个人。应用没有单独的访问控制，能做什么只看角色。自定义角色、资源白名单、Web App 访问控制都在企业版。
- **检查**：一个准入装饰器依次做登录、CSRF、角色和资源检查，资源 ID 从路径里取；资源不存在返回 404，被拒返回 403。列表在 SQL 里过滤。
- **返回**：应用的列表和详情带 `permission_keys`，前端据此决定卡片上显示哪些操作。
- **移出成员**：他名下资源的维护者改成工作区 owner。
- **教训**：旧路由要同时挂两种装饰器，一种在社区版放行、一种在企业版放行，漏挂一个就等于没有检查（GHSA-94wf）。
- **审计**：社区版没有。企业版有，但没有成功 / 失败字段，在线只能查 90 天。

**RAGFlow**（1.1.0，后端已用 Go 重写；对照最后的 Python 版 0.27.3）

- **角色**：一个账号就是一个团队。团队成员角色取 owner、admin、normal、invite，admin 在开源代码里基本没用上，只有 owner 能邀请和移除成员。另有 `is_superuser` 超级管理员，用独立的管理服务。
- **资源**：知识库、工作流、记忆有可见范围 `me` 或 `team` 两档，不能按人或部门授权。官方文档说只有所有者能删除和改共享范围，但 Go 版代码里数据集的成员操作也含删除和共享，文档和代码对不上。
- **检查**：Go 版把判断收进一个校验器 `internal/permission/`：
  - 等级按位编码：read=1、write=2、manage=4、owner=8，用一张映射表把动作归到等级。
  - 列表先套 `QueryScope` 再分页，无权时条件是 `1 = 0`；无权访问一律按「不存在」返回。
  - 更新前先给记录加行锁再复查；新建时同时写入所有者。
  - `CheckDependencies` 要求调用者和入口资源的所有者都能访问被引用的资源，防止借智能体读到本来读不到的知识库。
- **返回**：Go 版列表每行带 `operator_permission`；1.1 的搜索设置页据此禁用整张表单。
- **前端**：路由守卫只判断是否登录；按钮基本不按权限隐藏，文档承认成员能看到删除按钮，点了才报错。
- **审计**：开源版没有，几个记日志的函数都是空实现。
- **其他**：API Key 明文存储、不过期、等同整个团队的权限；令牌放在 localStorage，Cookie 不设 HttpOnly。

**FastGPT**（文档 4.19.x；团队与权限功能在商业版）

- **授权表**：一张 `resource_permissions` 同时存团队权限和资源权限。主体可以是成员、群组、部门；部门是树，成员自动带上所有上级部门的授权。
- **编码**：位掩码，读、写、管理三位，所有者是全 1。资源可以有专属能力位，例如应用的「看对话记录」单独一位。
- **合并**：只要有个人授权，就只看个人那条，显式给 0 等于拒绝；没有个人授权时，群组和部门取并集。
- **授权上限**：所有者可以授任何等级；有「管理」的其他人不能授「管理」，也不能改已经是「管理」的那一行；没有「管理」的人不能授权。这条只写在前端代码里，协作者接口在商业版，后端是否同样检查未能确认。
- **返回**：每个应用带 `permission` 对象（`isOwner`、`hasWritePer`、`hasManagePer` 等），列表页的编辑、移动、权限、删除按钮直接看它；删除要求所有者。
- **文件夹**：子资源默认继承文件夹的授权，写入时物化。移动资源时并入目标文件夹的授权，曾让只读者拿到「管理」（GHSA-qprx）。
- **审计**：存在独立的日志库，业务事务提交后异步写入；查看页在商业版。

**Open WebUI**（0.14.3）

- **角色**：只有 pending、user、admin。细的功能开关挂在用户组上，例如能不能建知识库、能不能分享、能不能公开，默认大多关闭；用户组可以嵌套，成员继承上级组的权限。
- **授权表**：`access_grant`，主体是用户、用户组或 `*`（全体登录用户），权限只有 read、write，和平台的 `resource_grant` 几乎一样。授权只做并集，没有拒绝。
- **只有两档的后果**：有 write 的人就能删除资源和改授权。
- **管理员**：默认绕过所有资源权限，由 `BYPASS_ADMIN_ACCESS_CONTROL` 控制，默认开。
- **检查**：列表把「所有者或存在授权」拼成 SQL 的 EXISTS 条件；没有「能公开」开关的人设置的 `*` 授权会被剥掉。
- **返回**：`write_access`。
- **审计**：开源版就有，中间件把请求写成 JSON 行文件，默认关闭。

**MaxKB**（v2.10.11-lts）

- **两层**：系统管理员、工作空间管理员、普通用户三类角色，加按用户的资源授权：查看、管理、跟随角色。管理员和工作空间管理员看得到全部资源。
- **下发方式**：登录时把用户对每个资源的权限串都放进个人信息，资源一多就膨胀；资源接口本身不带权限字段。
- **检查**：普通用户的列表用 SQL 过滤，只取有查看授权的资源 ID。
- **审计**：`log` 表，用装饰器记录。IP 取 `X-Forwarded-For` 的第一项，和平台现在的问题一样；只脱敏请求体顶层的 password。查看页在 X-Pack，默认保留 180 天。
- **版本**：用户、角色、资源授权在发布说明里标为 X-Pack，社区版能用到什么程度未能确认。

**LobeHub**（canary 分支，最新发布 2.3.11）

- **权限码**：格式是 `资源:动作:范围`，范围取 `all`（工作区全部）或 `owner`（仅自己创建的）。角色到权限码的矩阵写在代码里，不进数据库。另有 `users.role` 一套旧角色，两套并存。
- **资源授权表**：`resource_permissions`，等级只有 view、use、edit，每类资源只开放用得上的几级；`user_id` 为空表示工作区全员的基线，个人授权只能在基线上提升。「管理」不进表，由创建者或持有 `:all` 的角色决定。
- **判定顺序**：工作区边界 → 私有资源只给创建者 → 角色能力上限 → 创建者或持有 `:all` → 全员基线或个人授权。
- **返回**：`canManage` 等字段。前端四层：按钮用 hook，页面用守卫组件，组件用资源门禁，数据行用行级 hook。
- **开源版现状**：工作区和权限中间件是一律放行的桩，云版换成真实实现。
- **教训**：每个数据模型的查询都手写 `userId` 条件，已经出了 4 起越权；其中一次修复的测试只断言「有 where 条件」，没测 A 看不到 B 的数据。
- **会话**：Better Auth 开了 120 秒的 Cookie 缓存，吊销会话最多晚两分钟生效。

### 2.3 越权漏洞的共同根因

| 根因 | 例子 | 平台怎么防 |
| --- | --- | --- |
| 只在前端隐藏，接口不拦 | Dify 2025 年公布的一批（[GHSA-6pw4](https://github.com/langgenius/dify/security/advisories/GHSA-6pw4-jqhv-3626)、[GHSA-hqcx](https://github.com/langgenius/dify/security/advisories/GHSA-hqcx-598m-pjq4) 等）：编排、导出 DSL、启停站点只在界面上隐藏；Dify [GHSA-jg5j](https://github.com/langgenius/dify/security/advisories/GHSA-jg5j-c9pq-w894)：日志页拦了，`chat-messages` 接口没拦 | 后端每个接口都挂权限依赖，由测试检查（9.3） |
| 两条鉴权链路，各在一种模式下放行 | Dify [GHSA-94wf](https://github.com/langgenius/dify/security/advisories/GHSA-94wf-cjw5-5974)：模型启停接口漏挂管理员装饰器，另一个 RBAC 装饰器在社区版默认放行，普通成员能停掉整个工作区的模型；LobeHub 开源版的权限中间件是一律放行的桩 | 只有一条鉴权链路，默认拒绝 |
| 分支提前返回，或漏调检查 | RAGFlow [GHSA-c6q8](https://github.com/infiniflow/ragflow/security/advisories/GHSA-c6q8-23rp-32cv)：OpenAI 兼容分支提前 return，可以运行别人的私有智能体；Open WebUI [CVE-2026-44558](https://github.com/open-webui/open-webui/security/advisories/GHSA-7rjh-px4v-5w55)：频道接口漏调授权过滤，普通用户能把频道设为公开；LobeHub [CVE-2026-54157](https://osv.dev/vulnerability/GHSA-xmwj-c75x-6346)：代理接口漏了鉴权 | 检查放在路由依赖里，不散在函数体中 |
| 按 ID 取对象，不带归属条件 | Dify [GHSA-9c9q](https://github.com/langgenius/dify/security/advisories/GHSA-9c9q-5rj5-mjj2)：文件预览只按 file_id 查，能跨租户读文件；Dify [GHSA-ccrj](https://github.com/langgenius/dify/security/advisories/GHSA-ccrj-frp2-c945)：不校验对象属于 URL 里的应用；LobeHub [CVE-2026-23522](https://osv.dev/vulnerability/GHSA-j7xp-4mg9-x28r)、[CVE-2026-58580](https://osv.dev/vulnerability/CVE-2026-58580)、[CVE-2026-59100](https://osv.dev/vulnerability/CVE-2026-59100)；MaxKB [GHSA-cxff](https://github.com/1Panel-dev/MaxKB/security/advisories/GHSA-cxff-h4r6-fqgj) | 取单个资源一律经过 `require_resource()`，列表一律带 `visible_filter()`；跨用户回归测试 |
| 请求体里的 ID 不鉴权 | MaxKB [GHSA-223f](https://github.com/1Panel-dev/MaxKB/security/advisories/GHSA-223f-r4v5-8782)：转授接口把请求体里的 folder_ids 当作授权目标，塞进别人的应用 ID 就拿到「管理」；Dify [GHSA-5vmp](https://github.com/langgenius/dify/security/advisories/GHSA-5vmp-5q9h-hmr7)：不校验 `external_knowledge_api_id` 属于本租户 | 请求体里出现的每个资源 ID 逐个鉴权 |
| 信任请求里的身份参数 | RAGFlow [CVE-2025-25282](https://github.com/infiniflow/ragflow/security/advisories/GHSA-wc5v-g79p-7hch)：直接用 URL 里的 tenant_id，能列出或添加任意团队的成员；LobeHub [CVE-2026-39411](https://osv.dev/vulnerability/GHSA-5mwj-v5jw-5c97)：身份请求头只做了 XOR 混淆，可以伪造成任意用户 | 身份只从会话里取 |
| 引用的资源不复核 | FastGPT [CVE-2026-61643](https://github.com/labring/FastGPT/security/advisories/GHSA-93r3-wqq3-c5ch)：保存和运行工作流时不复核引用的工具集；Open WebUI [CVE-2026-45398](https://github.com/open-webui/open-webui/security/advisories/GHSA-4g37-7p2c-38r9)：检索接口放过了知识库 ID；LobeHub [CVE-2026-59098](https://osv.dev/vulnerability/CVE-2026-59098)：对话检索时不限知识库文件的归属 | 保存、发布、运行三处都复核引用的资源 |
| 合并或继承授权时放大了权限 | FastGPT [GHSA-qprx](https://github.com/labring/FastGPT/security/advisories/GHSA-qprx-ccxg-8qvc)：移动资源时并入目标文件夹的授权，只读者拿到「管理」；修复后又被报绕过（[GHSA-8977](https://github.com/labring/FastGPT/security/advisories/GHSA-8977-4mff-9w34)） | v1 不做文件夹；以后做时，移动不能让任何人的权限变高 |
| 内部开关暴露给外部 | Open WebUI [CVE-2026-45365](https://github.com/open-webui/open-webui/security/advisories/GHSA-v6qf-75pr-p96m)：内部用的 `bypass_filter` 写成了路由函数的参数，FastAPI 自动把它绑成 query 参数，请求里加 `?bypass_filter=true` 就跳过模型权限 | 内部开关不出现在路由函数和依赖函数的参数里 |
| 只在开始时检查一次 | Open WebUI [CVE-2026-154795](https://github.com/open-webui/open-webui/security/advisories/GHSA-xq59-mj6h-rmgr)：待处理文件的流式接口只在打开时检查，之后轮询最长一小时不再复核，被收回权限的人还能继续收到记录 | 长连接定期复核权限 |
| 凭据可推算 | RAGFlow [CVE-2025-69286](https://github.com/infiniflow/ragflow/security/advisories/GHSA-9j5g-g4xm-57w7)：API Key 和分享令牌用同一种方式生成，可以互相推出；Dify [GHSA-fw4f](https://github.com/langgenius/dify/security/advisories/GHSA-fw4f-cghv-2v33)：API Key 用 `random` 生成 | 令牌一律用 `secrets` 生成，库里只存哈希 |
| 出错时放行 | Dify 读取应用访问方式失败时回落为公开（[enterprise_service.py](https://github.com/langgenius/dify/blob/main/api/services/enterprise/enterprise_service.py)）；限流在 Redis 出错时放行（[account_security_gateway.py](https://github.com/langgenius/dify/blob/main/api/services/account_security_gateway.py)） | 权限相关的异常一律拒绝 |

---

## 3. 平台的权限模型

### 3.1 两层结构

```text
平台功能权限（RBAC）                      资源权限（资源级角色）
用户 / 部门 ──角色──▶ 权限码               用户 / 部门 / 全员 ──等级──▶ 某个资源
       │                                         │
       ├─ 页面、菜单                              ├─ 列表里看得到哪些
       └─ 不针对资源的按钮（新建…）                └─ 针对这个资源的按钮（编辑、发布、授权、删除…）
```

两层同时生效。几个例子：

- **新建知识库**：要有权限码 `knowledge.create`，搭建者及以上才有。
- **往知识库 A 上传文档**：要在 A 上有「编辑」。
- **把知识库 A 绑到智能体 X**：要在 A 上有「使用」，并且在 X 上有「编辑」。
- **删除知识库 A**：要是 A 的所有者，或者有 `knowledge.manage_any`。
- **员工在前台和智能体 X 对话**：要在 X 上有「使用」。如果 X 绑了受控知识库，员工本人还得对那个知识库有「使用」，否则检索时跳过它。

### 3.2 主体

| 类型 | 说明 |
| --- | --- |
| 用户 | 有账号的人 |
| 部门 / 用户组 | 树形结构。以后可以从企业微信、钉钉、飞书同步 |
| 全员 | 所有在职账号。用于「全员可用」的智能体，免得去给根部门授权 |
| API Key | 外部系统调用时的身份，只能使用它绑定的那一个智能体 |
| 系统 | 定时任务、迁移脚本。只出现在审计的操作者里，不参与授权 |

### 3.3 平台角色与权限码

角色只是一组权限码的打包。前端和后端都只认权限码，不认角色名，所以以后改成在后台配置角色时，代码不用动。Dify 和 LobeHub 也是这样：后端把角色换算成权限码下发，前端只认权限码；LobeHub 的角色矩阵也写在代码里。

| 角色 | 给谁 | 权限码 |
| --- | --- | --- |
| 管理员 admin | 平台管理员 | 全部，`*.read_any` 除外（见问题 3） |
| 搭建者 builder | 建知识库、配智能体的人 | `knowledge.create`、`agent.create`、`model.read`、`tool.read`、`iam.directory.read` |
| 成员 member | 普通员工 | 没有后台权限。前台能用哪些智能体，由资源权限决定 |
| 审计员 auditor（可选） | 安全或合规人员 | `audit.log.read`、`audit.log.export`，以及各项 `iam.*.read` |

两类权限码要单独说明：

- `iam.directory.read` 的意思是「能搜到人和部门」。搭建者共享知识库时要用到它，但看不到账号状态、角色这些管理信息。
- 带 `_any` 的权限码让持有者不经授权就能处理所有资源，相当于 LobeHub 权限码里的 `:all` 范围：
  - `knowledge.manage_any`、`agent.manage_any`：列出全部、改授权、转让、删除。管理员默认有。
  - `knowledge.read_any`、`agent.read_any`：直接看内容（文档、分块、对话记录）。默认不给任何角色，见问题 3。

完整清单见[第 8 节](#8-按钮与权限码)。

### 3.4 资源权限等级

可授的四级逐级包含：管理 ⊇ 编辑 ⊇ 使用 ⊇ 查看。所有者不是授出来的：每个资源只有一个，记在资源表的 `owner_id` 上，比「管理」多出授「管理」、转让和删除。

| 资源 | 查看 | 使用 | 编辑 | 管理 | 所有者另有 |
| --- | --- | --- | --- | --- | --- |
| 知识库 | 看配置、文档列表，做命中测试 | 绑定到自己的智能体；受控知识库里，前台员工要有这一级才检索得到 | 上传、删除、启停文档，改分块和检索参数 | 授权，最多授到「编辑」 | 授「管理」、转让、删除 |
| 智能体 | 看配置和版本 | 在前台对话 | 改草稿、调试、发布、回滚 | 授权（最多授到「编辑」）、管理 API Key、看所有人的对话记录 | 授「管理」、转让、删除 |
| 已安装工具 | — | 绑定到智能体 | — | — | — |
| 模型 | — | 在智能体里选用 | — | — | — |

几处取舍：

- **删除和转让只给所有者**：RAGFlow 的文档和 FastGPT 都这么做。Open WebUI 只有 read、write 两档，结果有 write 的人就能删除和转授。
- **「看所有人的对话记录」放在「管理」**：员工和智能体的对话属于个人数据，能改提示词的人不一定该看。FastGPT 把它单列成一个能力位。
- **工具和模型只开放「使用」一级**：它们没有所有者，安装、配置和授权由权限码 `tool.manage`、`model.manage` 管；新增时默认授给全员「使用」，需要限制再收窄。LobeHub 也按资源类型限定可用的等级。
- **知识库里的文档不单独授权**：权限跟着知识库走，上传者不因为上传获得额外权限。RAGFlow 里，被移出团队的人仍能读、改、删自己传到共享知识库里的文档。

动作到等级的对应写成一张映射表，放在后端，前后端都从它取。RAGFlow 新版也是这么做的。示意：

```python
# app/iam/permissions.py（示意）
class Level(IntEnum):
    VIEW = 1
    USE = 2
    EDIT = 3
    MANAGE = 4
    OWNER = 5  # 不进授权表，由 owner_id 得出


ACTION_LEVEL = {
    "knowledge_base": {
        "view": Level.VIEW,
        "use": Level.USE,
        "edit": Level.EDIT,
        "grant": Level.MANAGE,
        "transfer": Level.OWNER,
        "delete": Level.OWNER,
    },
}

# 持有 knowledge.manage_any 时，这几个动作不看等级
MANAGE_ANY_ACTIONS = {"grant", "transfer", "delete"}
```

### 3.5 有效权限怎么算

对用户 U 和资源 R，按顺序判断：

1. U 的账号已禁用：一律拒绝。
2. U 是 R 的所有者：等级为「所有者」。
3. 否则收集三类授权，取其中最高的一级：
   - 直接授给 U 的；
   - 授给 U 所在部门的。如果部门授权向下继承，上级部门的授权也算，见问题 2；
   - 授给「全员」的。
4. 按映射表，由等级得出 U 能做的动作。
5. U 有 `knowledge.manage_any` 这类权限码：再加上授权、转让、删除，并且在列表里能看到全部资源；有 `knowledge.read_any` 时再加上查看内容。
6. 一个动作也没有：对 U 来说这个资源不存在。

不设「拒绝」规则，授权只能增加权限。FastGPT 允许用个人授权覆盖部门授权来降权，于是要专门解释哪一条优先；Open WebUI 和 LobeHub 都只做并集或只能提升。一旦有拒绝规则，「取最高的一级」就会变成「哪条规则优先」，出了问题很难排查。

### 3.6 检查放在哪

一次请求要过四道检查。前三道在接口里，第四道在智能体运行时。

| 位置 | 做什么 | 接口 |
| --- | --- | --- |
| 路由依赖 | 有没有这个权限码；资源类接口先查对路径上的资源能不能做这个动作 | `require_permission("iam.user.create")`、`require_resource("knowledge_base", "kb_id", "edit")` |
| service | 一个操作涉及多个资源时逐个检查，例如把知识库绑到智能体；请求体里出现的资源 ID 也在这里查 | `authorize(principal, action, resource)` |
| SQL | 列表只查看得见的行，分页和计数才准 | `visible_filter(principal, "knowledge_base", "view")`，返回 SQLAlchemy 条件 |
| 运行时 | 重新检查快照里引用的资源；受控知识库再按当前员工过滤 | 同上，架构文档 9.5、12.3 节已有 |

两条约定：

- **404 还是 403**：对一个资源一个动作也没有时返回 404，不暴露「这个 ID 存在」；有别的动作、唯独没有这一个时返回 403。Dify 的准入装饰器也区分这两种，RAGFlow 新版则一律按「不存在」处理。
- **运行时用谁的权限**：
  - 智能体引用的普通资源（工具、模型、普通知识库）按发布人的授权使用。发布人失去权限后，智能体也就用不了它们了。RAGFlow 的 `CheckDependencies` 同样要查入口资源所有者的权限。
  - 受控知识库按当前员工本人的权限检索。员工不能借智能体读到自己读不到的受控知识库（[ASVS 5.0 第 8.3.3 条](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x17-V8-Authorization.md)）。

列表 SQL 大致如下：

```sql
SELECT kb.*
FROM knowledge_base kb
WHERE kb.deleted_at IS NULL
  AND (
    kb.owner_id = :user_id
    OR EXISTS (
      SELECT 1
      FROM resource_grant g
      WHERE g.resource_type = 'knowledge_base'
        AND g.resource_id = kb.id
        AND g.level >= :min_level
        AND (
          (g.subject_type = 'user' AND g.subject_id = :user_id)
          OR (g.subject_type = 'group' AND g.subject_id = ANY(:group_ids))
          OR g.subject_type = 'everyone'
        )
    )
  );
```

- 持有 `knowledge.manage_any` 的人不加这段条件。
- `:group_ids` 是用户所在的部门；部门授权向下继承时，还要加上这些部门的上级。它在每次请求开始时算一次。

### 3.7 前端的四个层面

| 层面 | 前端怎么做 | 后端怎么保证 |
| --- | --- | --- |
| 页面 | 路由的 `meta.perm` 写权限码，守卫不通过就进 403 页；菜单用同一份路由表过滤 | 页面背后的每个接口都挂了权限依赖 |
| 按钮 | 全局按钮用 `<Can perm="knowledge.create">`；资源按钮用 `<Can :resource="kb" action="delete">`，只看接口返回的 `my_actions` | 接口自己再查一遍 |
| 组件、字段 | 同上。例如审计详情里的 IP、模型供应商的密钥配置区 | 响应模型按权限去掉字段，不靠前端藏 |
| 数据 | 不参与，拿到什么就显示什么 | `visible_filter()` |

资源的列表和详情里，每一项都带上当前用户能做的动作：

```json
{
  "id": "kb_7f3a",
  "name": "产品手册",
  "owner": { "id": "u_12", "name": "张三" },
  "my_actions": ["view", "use", "edit", "grant"]
}
```

- **前端不自己推算权限**：Dify 返回 `permission_keys`，FastGPT 返回 `permission` 对象，Open WebUI 返回 `write_access`，LobeHub 返回 `canManage`。MaxKB 是反例：登录时把每个资源的权限串都塞进个人信息，资源一多就膨胀。
- **返回动作而不是等级**：管理员的 `*.manage_any` 不对应任何一个等级。后端把等级和权限码合起来算好，前端就不用再拼。
- **隐藏还是置灰**：没权限的按钮直接不显示，不做置灰加提示；只有状态不允许时才置灰，例如没有已发布的版本时，「回滚」置灰。

### 3.8 防止越权的规则

**管理授权**

1. **能改授权的人**：所有者、有「管理」的人、有 `*.manage_any` 的管理员。所有者和管理员可以授到「管理」；只有「管理」的人最多授到「编辑」，不能改或移除别的「管理」，但可以移除自己。这条规则和 FastGPT 前端代码里的一致（已核对源码），平台在后端执行。
2. **所有者**：不能被移除，只能转让。转让由所有者或管理员发起，接收方必须是在职账号，原所有者保留「管理」。
3. **授给全员**：需要权限码 `iam.grant.everyone`。Open WebUI 也把「能公开」单独做成开关，默认关闭。
4. **平台角色**：只能由管理员分配；不能改自己的角色；系统里至少保留一名在职管理员；管理员和审计员只能分给个人，不能分给部门。
5. **人员变动**：禁用账号时作废他的所有会话；移出部门后立即失去该部门的授权；删除账号时，名下资源转给指定的人。Dify 移出成员时，把他的资源转给工作区 owner。

**写接口**

1. 身份只从会话里取，请求里的 tenant、owner、user 一类参数不作为身份依据。
2. 请求体里出现的每个资源 ID（批量操作、绑定、引用）都要逐个鉴权，只验证它存在不够。
3. 更新接口的请求模型只列可改的字段；`owner_id`、授权、可见范围各走单独的接口。LobeHub 的更新接口用字段白名单挡住了 userId 和 visibility。
4. 内部开关（跳过检查、以系统身份执行）不能写成路由函数或依赖函数的参数：FastAPI 会把这类参数自动当成 query 参数。Open WebUI 的修复是改从 `request.state` 读取。
5. 权限相关的异常一律拒绝，不回落为放行。

### 3.9 权限变更多快生效

- **下一次请求就生效**：会话里只存用户 ID，不存角色和权限，每次请求都从数据库取，可以加短时缓存。六家都是这样。
- **缓存带版本号**：用户的角色、部门、授权一有变化，版本号加一，旧缓存就自然失效了。
- **会话作废立即生效**：会话每次请求都查 Redis，不在 Cookie 里缓存。LobeHub 用的 Better Auth 开了 120 秒的 Cookie 缓存，吊销会话最多晚两分钟。
- **长连接定期复核**：智能体运行的事件流这类长连接，建立时检查一次，之后定期复核；账号禁用或会话作废时主动断开。Open WebUI 的 CVE-2026-154795 就是只在打开时查了一次。
- **前端**：
  - 启动时从 `/api/me` 取一次权限码。
  - 每收到一次 403 就重新取一次再渲染；窗口重新获得焦点时也取一次，做节流。
  - 权限只放在内存里，不存进 localStorage。中途短暂显示旧按钮没关系，点下去后端会拒绝。

### 3.10 以后怎么演进

| 需求 | 怎么改 | 影响 |
| --- | --- | --- |
| 要在后台自己配置角色 | 加 `role`、`role_permission` 两张表，内置角色作为初始数据写入。MaxKB 要求自定义角色必须继承一个内置角色，可以参考 | 前后端只认权限码，调用方不改 |
| 要文件夹继承、跨部门共享链 | 授权实现换成 OpenFGA，或在 SQL 里加文件夹的祖先关系表。移动资源时不能让任何人的权限变高 | `authorize()`、`visible_filter()` 的签名不变；换成 OpenFGA 后，列表过滤要先取 ID 再查库 |
| 要临时授权 | `resource_grant`、`role_binding` 加 `expires_at`，过滤条件里加一句。LobeHub 的角色绑定表就有这个字段 | 只改 iam 模块内部 |
| 要按时间、网络等条件限制 | 在 `authorize()` 的 `context` 里加条件 | 同上 |

---

## 4. 认证（从简）

| 项 | 做法 | 依据 |
| --- | --- | --- |
| 账号来源 | 管理员在后台新建；第一个管理员用命令行创建 | 不开放自助注册；系统里不留默认账号（ASVS 6.3.2） |
| 初始密码 | 随机生成，只显示一次，首次登录必须修改 | ASVS 6.4.1 |
| 登录 | 账号加密码。错误提示统一为「账号或密码错误」 | 防止探测账号是否存在；Dify 1.9.0 修过登录接口能探出邮箱是否注册的问题（[GHSA-9qpf](https://github.com/langgenius/dify/security/advisories/GHSA-9qpf-wcv3-w3qx)） |
| 密码存储 | Argon2id，参数不低于 m=19456 KiB、t=2、p=1；存成 PHC 格式字符串，以后调参可以平滑升级 | [OWASP 密码存储](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) |
| 密码规则 | 默认最短 15 位，可以调低，但不低于 8 位；比对常见弱口令表；允许空格和中文；不强制字符组合，不强制定期修改 | [NIST SP 800-63B-4 第 3.1.1.2 节](https://pages.nist.gov/800-63-4/sp800-63b/authenticators)要求单因素登录至少 15 位；ASVS 6.2.1 的下限是 8 位；和等保的冲突见问题 5 |
| 登录限流 | 按账号、按 IP 各设一个令牌桶，复用现有的 `TokenBucketLimiter`。同一账号连续失败 10 次锁定 15 分钟，管理员可以解锁。锁定时间不宜太长，否则别人可以故意输错把账号锁住；Dify 是 5 次锁 24 小时 | NIST 要求连续失败不超过 100 次；等保要求「限制非法登录次数」 |
| 会话 | 登录成功后生成 32 字节随机 ID，Redis 里用它的哈希作键；同一用户的所有会话再放进一个集合，便于列出和强制下线 | ASVS 7.2.3（至少 128 位）、7.2.4（登录后换新 ID） |
| Cookie | `__Host-ap_session`，设 HttpOnly、Secure、SameSite=Strict、Path=/，不设 Domain | [RFC 10017](https://www.rfc-editor.org/rfc/rfc10017.html) 第 6.1 节；[NIST 会话管理](https://pages.nist.gov/800-63-4/sp800-63b/session) |
| 超时 | 闲置 1 小时、最长 24 小时，都可以配置 | [NIST AAL2 的建议值](https://pages.nist.gov/800-63-4/sp800-63b/aal)；等保「登录连接超时自动退出」 |
| CSRF | 写操作检查 `Sec-Fetch-Site`，值为 `cross-site` 就拒绝；浏览器没带这个头时，改为检查 `Origin`。api-client 另外给写请求自动加一个自定义请求头，后端要求它存在 | [OWASP CSRF 速查表](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)；RFC 10017 第 6.1 节 |
| 退出与下线 | 退出时删除会话；管理员可以让某人下线；禁用账号、重置密码时作废他的所有会话 | ASVS 7.4.1、7.4.2、7.4.5 |
| Redis 不可用 | 拒绝登录，不放行。会话本来就存在 Redis 里 | Dify 的限流在 Redis 出错时放行，是反例 |
| 暂不做 | 自助注册、找回密码（先由管理员重置）、双因素、OIDC 单点登录 | 用户表预留 `source` 字段，以后加 `user_identity` 表 |

前后端同域部署（nginx 同时托管 `/admin/`、`/` 和 `/api/`）时，RFC 10017 第 7.1 节认为直接用服务端 Cookie 会话就够了，令牌不必进浏览器。以后接 OIDC，也是后端作为机密客户端去换令牌，浏览器手里仍然只有会话 Cookie。

**现有代码先改三处**：

1. **审计 IP 可以伪造**：`app/iam/service.py` 的 `_extract_client_ip` 取 `X-Forwarded-For` 的最左值，而 nginx 的 `$proxy_add_x_forwarded_for` 只是把真实地址追加在客户端自带的值后面，最左值由客户端决定。
   - 改法：nginx 在最外层时，把 `X-Forwarded-For` 直接设成 `$remote_addr`；uvicorn 用 `--forwarded-allow-ips` 只信任 nginx；代码直接用 `request.client.host`。
   - uvicorn 的代理头中间件会[从右往左取第一个不受信任的地址](https://raw.githubusercontent.com/Kludex/uvicorn/main/uvicorn/middleware/proxy_headers.py)；连接方本身不受信任时，直接忽略这个头。
   - 别人踩过同样的坑：Dify 取 `X-Forwarded-For` 的第一项做 IP 限流，换着头就能绕过，1.18.0 修复（[GHSA-6j8g](https://github.com/langgenius/dify/security/advisories/GHSA-6j8g-rp8v-55vr)）；MaxKB 的操作日志也取第一项。
2. **审计操作者靠自报**：`X-Admin-Actor` 请求头让持有令牌的人自己声明身份。会话登录上线后删掉。
3. **静态令牌闸门**：`ADMIN_API_TOKEN` 在会话登录上线后从生产环境移除，测试改用会话夹具。

---

## 5. 审计中和权限有关的部分

| 要点 | 做法 | 依据 |
| --- | --- | --- |
| 记哪些事件 | 认证：登录成功、失败、锁定，退出，被下线<br>账号：新建、修改、禁用、删除；角色分配和收回；部门成员变动<br>授权：资源授权的增删改，所有者转让，被拒绝的访问<br>审计本身：审计日志的查看和导出 | [ASVS 16.3.1、16.3.2](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x25-V16-Security-Logging-and-Error-Handling.md)；[OWASP 日志词表](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Vocabulary_Cheat_Sheet.html)；等保要求审计员自己的操作也要审计 |
| 记业务事件，不存原始请求 | 一条记录说清「谁把什么从什么改成了什么」，不整段保存请求体。请求体里可能有密钥和个人信息，脱敏容易漏 | FastGPT、Dify 企业版、MaxKB 都记业务事件；MaxKB 只脱敏顶层的 password；Open WebUI 存的是截断后的原始请求 |
| 动作名 | 沿用 `模块.对象.动作`，如 `iam.grant.update`。另存一列分类（authn、authz、user、session、privilege），对应 OWASP 词表，以后接入 SIEM 时不用再映射 | 现有的 `model_hub.provider.create` |
| 字段 | 在现有字段上增加：操作者类型、操作者名称快照、结果（成功 / 失败 / 被拒绝）、错误码、资源名称快照、User-Agent、trace_id。变更类事件在 `summary` 里放改前改后的值，并做脱敏。操作者不设外键，删了账号记录还在 | 等保要求记录「事件是否成功」；ASVS 16.2.1。Dify 企业版的审计没有结果字段，查不出「谁试过但被拒了」 |
| 失败也要留下 | 成功的变更和业务数据在同一事务里写；失败和被拒绝的事件另开会话写，主事务回滚也不受影响 | 现有的 `record_audit()` 只支持前一种 |
| 只追加 | 迁移里加触发器，拒绝 UPDATE 和 DELETE；收回应用账号的 UPDATE、DELETE、TRUNCATE 权限；表的属主和应用账号分开，应用账号关不掉触发器 | ASVS 16.4.2；等保要求审计记录「避免受到未预期的删除、修改或覆盖」。调研的几家都没有在数据库层做这一条 |
| 保留期 | 按月分区，至少保留 1 年（架构文档 8.7 节）。法定下限是 6 个月 | 《网络安全法》2025 年修正后为第二十三条（据整合文本，以正式公布的全文为准）。Dify 企业版在线可查 90 天，MaxKB 默认 180 天 |
| 被拒绝访问的量 | 同一用户访问同一接口被拒，每分钟只记一条并附上次数，防止审计表被刷爆 | — |
| 防篡改（可选，v1 不做） | 每行记录带上上一行的哈希，形成哈希链；定期导出到独立存储 | ASVS 16.4.3 |

---

## 6. 数据表

表名沿用架构文档第 8.2 节，只有 `user` 改成 `app_user`，因为 `user` 是 PostgreSQL 的保留字。

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `app_user` | id, username, display_name, email, status, password_hash, must_change_password, locked_until, source, last_login_at, created_at, updated_at, deleted_at | status 取 active、disabled；「已锁定」由 locked_until 判断；source 现在只有 local。不放角色字段，角色只在 `role_binding` 里，LobeHub 两套角色并存是反例 |
| `user_group` | id, name, parent_id, source, external_id, sort_order | 部门或用户组，树形结构 |
| `user_group_closure` | ancestor_id, descendant_id, depth | 祖先关系表，一次查询就能拿到某个部门的全部上级或全部下级 |
| `user_group_member` | group_id, user_id, source | — |
| `role_binding` | subject_type, subject_id, role, granted_by, granted_at | 主体可以是用户或部门，例如让整个研发部都成为搭建者；管理员和审计员只能绑给个人 |
| `resource_grant` | resource_type, resource_id, subject_type, subject_id, level, granted_by, granted_at | 见下方说明 |
| 资源表上的 `owner_id` | — | 知识库、智能体等表里已有；所有者不写进授权表 |
| `api_key` | id, agent_id, name, prefix, key_hash, created_by, expires_at, last_used_at, revoked_at | 架构文档里已有，这里补上过期和吊销 |
| `audit_log`（扩展） | 见第 5 节 | `resource_id` 改为可空，例如未知账号登录失败时没有资源 |
| Redis 会话 | `sess:{会话 ID 的哈希}` 存用户 ID、创建时间、最近活动、IP、UA；`sess:user:{用户 ID}` 存这个用户的会话集合 | 不建表，登录历史去审计里查 |

`resource_grant` 的约定：

- `level` 用 smallint：1 查看、2 使用、3 编辑、4 管理。所有者不在这张表里。
- `subject_type` 取 user、group、everyone；授给全员时 `subject_id` 写 `*`，唯一约束照样生效。Open WebUI 也用 `*` 表示全员。
- 唯一约束 (resource_type, resource_id, subject_type, subject_id)；另建索引 (subject_type, subject_id, resource_type)。
- `resource_id` 用 `varchar(128)`，因为现有资源的 ID 既有 UUID，也有 `prv_…` 这类带前缀的字符串。

权限码、角色、动作到等级的映射都不进数据库，统一写在 `app/iam/permissions.py`。

---

## 7. 页面

页面遵循全局界面约定：

- 页头只有标题。
- 筛选框不加标签，占位文字写字段名。
- 计数只在分页条里出现一次。
- 状态用颜色加短词表示。
- 风险提示写在确认弹窗里。
- 空态只有一句话。

**后台**

| 页面 | 路由 | 需要 | 内容 |
| --- | --- | --- | --- |
| 登录 | `/login` | 公开 | 账号、密码；首次登录跳到修改密码 |
| 修改密码 | `/password` | 已登录 | 当前密码、新密码 |
| 用户 | `/iam/users` | `iam.user.read` | 表格列：姓名、账号、部门、角色、状态、最近登录<br>筛选：关键词、部门、角色、状态<br>详情抽屉：基本信息、角色、所属部门、能访问的资源、会话、最近操作 |
| 部门与用户组 | `/iam/groups` | `iam.group.read` | 左边部门树，右边成员表 |
| 角色 | `/iam/roles` | `iam.role.read` | 角色列表；每个角色的权限码矩阵（只读）；角色成员 |
| 在线会话 | `/iam/sessions` | `iam.session.read` | 表格列：用户、IP、设备、登录时间、最近活动 |
| 审计日志 | `/audit` | `audit.log.read` | 表格列：时间、操作者、动作、对象、结果、IP<br>筛选：时间范围、操作者、动作、结果、对象类型<br>详情抽屉：全部字段和改前改后对比 |
| 无权限 | `/403` | 已登录 | 「无权访问此页面」 |
| 资源的「授权」页签 | 嵌在知识库、智能体、工具、模型的详情页里 | 对该资源能「授权」 | 所有者一行置顶，不能移除；其余每行：对象、等级、授权人、时间；可以添加对象、改等级、移除；所有者和管理员还能转让 |

有 `*.manage_any` 的管理员在知识库、智能体列表里能看到全部资源；对没有内容权限的资源，详情页只显示基本信息和「授权」页签。

**前台**：登录、修改密码，以及没有可用智能体时的空态「暂无可用的智能体」。

**需要确认弹窗的操作**：

| 操作 | 弹窗里写什么 |
| --- | --- |
| 禁用账号 | 禁用后立即下线，且无法再登录 |
| 重置密码 | 原密码立即失效，该账号的所有会话下线；新密码只显示这一次 |
| 删除账号 | 选择名下资源转给谁 |
| 转让所有权 | 转让后你保留「管理」，不能再删除此资源 |
| 授给全员 | 所有在职员工都将获得所选权限 |
| 移除自己的授权 | 移除后你将无法再访问此资源 |
| 分配或收回管理员 | 写明对方将获得或失去的权限范围 |

---

## 8. 按钮与权限码

**按钮对应的权限**

| 页面 | 按钮 | 需要 |
| --- | --- | --- |
| 用户 | 新建 | `iam.user.create` |
| 用户 | 编辑 | `iam.user.update` |
| 用户 | 禁用、启用、解锁 | `iam.user.disable` |
| 用户 | 重置密码 | `iam.user.reset_password` |
| 用户 | 强制下线 | `iam.session.revoke` |
| 用户 | 删除 | `iam.user.delete` |
| 用户 | 分配角色 | `iam.role.assign` |
| 部门与用户组 | 新建、改名、移动、删除；添加、移除成员 | `iam.group.manage` |
| 在线会话 | 下线 | `iam.session.revoke` |
| 审计日志 | 导出 | `audit.log.export` |
| 知识库列表 | 新建 | `knowledge.create` |
| 知识库详情 | 上传文档、编辑配置 | `my_actions` 含 `edit` |
| 知识库详情 | 授权 | `my_actions` 含 `grant`；授给全员另需 `iam.grant.everyone` |
| 知识库详情 | 转让、删除 | `my_actions` 含 `transfer`、`delete`（所有者或管理员） |
| 智能体详情 | 编辑、调试、发布、回滚 | `my_actions` 含 `edit` |
| 智能体详情 | 授权、API Key、对话记录 | `my_actions` 含 `grant` |
| 智能体详情 | 转让、删除 | `my_actions` 含 `transfer`、`delete`（所有者或管理员） |

**v1 权限码清单**

审计员一列只在问题 1 选了「加审计员」时才有。如果按三员分立来做，管理员一列的审计权限要去掉。

| 权限码 | 含义 | 管理员 | 搭建者 | 成员 | 审计员 |
| --- | --- | --- | --- | --- | --- |
| `iam.directory.read` | 搜索人和部门（授权时用） | ✓ | ✓ | | ✓ |
| `iam.user.read` | 查看用户 | ✓ | | | ✓ |
| `iam.user.create` | 新建用户 | ✓ | | | |
| `iam.user.update` | 编辑用户 | ✓ | | | |
| `iam.user.disable` | 禁用、启用、解锁 | ✓ | | | |
| `iam.user.reset_password` | 重置密码 | ✓ | | | |
| `iam.user.delete` | 删除用户 | ✓ | | | |
| `iam.group.read` | 查看部门 | ✓ | | | ✓ |
| `iam.group.manage` | 管理部门和成员 | ✓ | | | |
| `iam.role.read` | 查看角色 | ✓ | | | ✓ |
| `iam.role.assign` | 分配角色 | ✓ | | | |
| `iam.session.read` | 查看在线会话 | ✓ | | | ✓ |
| `iam.session.revoke` | 强制下线 | ✓ | | | |
| `iam.grant.everyone` | 授权给全员 | ✓ | | | |
| `audit.log.read` | 查看审计 | ✓ | | | ✓ |
| `audit.log.export` | 导出审计 | ✓ | | | ✓ |
| `knowledge.create` | 新建知识库 | ✓ | ✓ | | |
| `knowledge.manage_any` | 所有知识库：列出、授权、转让、删除 | ✓ | | | |
| `knowledge.read_any` | 所有知识库：查看内容 | 见问题 3 | | | |
| `agent.create` | 新建智能体 | ✓ | ✓ | | |
| `agent.manage_any` | 所有智能体：列出、授权、转让、删除 | ✓ | | | |
| `agent.read_any` | 所有智能体：查看配置和对话记录 | 见问题 3 | | | |
| `tool.read` | 浏览已安装工具 | ✓ | ✓ | | |
| `tool.manage` | 安装、卸载、升级、授权工具 | ✓ | | | |
| `model.read` | 查看模型 | ✓ | ✓ | | |
| `model.manage` | 配置供应商与密钥、授权模型 | ✓ | | | |

---

## 9. 组件与共享函数

### 9.1 前端

两个应用都用的放进包里；只有后台用、依赖 Element Plus 的，先放在后台应用里。原因有两个：前台没有用 Element Plus；`store/web` 是独立的 pnpm 项目，不在这个工作区里。等出现第二个使用方，再抽成独立的包。

**两个应用共用的（放进包）**

| 名称 | 类型 | 用在 | 放在 |
| --- | --- | --- | --- |
| `PermissionCode`、`ResourceAction` 类型 | 类型 | 两个应用 | 从 OpenAPI 生成，由 `@agent-platform/api-client` 导出 |
| 等级的中文名 `LEVEL_LABELS` | 常量 | 授权面板、用户抽屉 | `@agent-platform/shared` |
| `can()` | 纯函数 | 路由守卫、`<Can>`、菜单 | `@agent-platform/shared` |
| `useSessionStore`（当前用户和权限码） | Pinia store | 两个应用 | 新包 `@agent-platform/auth` |
| `createAuthGuard()` | 函数 | 两个应用的路由 | `@agent-platform/auth` |
| `<Can>`、`useCan()` | 组件、组合式函数 | 按钮和组件的显隐，支持权限码和资源动作两种写法 | `@agent-platform/auth` |
| `filterRoutesByPerm()` | 函数 | 后台菜单 | `@agent-platform/auth` |
| 401 / 403 处理、`safeRedirect()` | 函数 | 两个应用 | `@agent-platform/auth`，挂到 api-client 的钩子上 |

**只有后台用的（放在后台应用里）**

| 名称 | 类型 | 用在 | 放在 |
| --- | --- | --- | --- |
| `ResourceGrantPanel` 授权面板 | 组件 | 知识库、智能体、工具、模型的详情页 | 后台 `src/components/iam/` |
| `SubjectPicker` 人和部门选择器 | 组件 | 授权面板、角色成员、部门成员、审计筛选。左边按人、部门搜索，右边是已选，参考 FastGPT 的成员弹窗 | 后台 `src/components/iam/` |
| `LevelSelect` 等级下拉 | 组件 | 授权面板；只列接口返回的 `grantable_levels` | 后台 `src/components/iam/` |
| `SubjectLabel` 人或部门的标签 | 组件 | 授权列表、审计列表、用户抽屉 | 后台 `src/components/iam/` |
| `AuditList` 审计列表 | 组件 | 审计页；用户抽屉里的「最近操作」；资源详情里的操作记录。后两处传入固定的筛选条件 | 后台 `src/components/audit/` |
| `StatusTag` 状态标签 | 组件 | 用户、会话、审计结果，以及其他模块 | 后台 `src/components/common/` |
| `CursorTable`、`useCursorList()` | 组件、组合式函数 | 所有列表页。分页条显示「共 N 条」，大表最多数到 10000，超过显示「10000+」 | 后台 `src/components/common/` |
| `FilterBar` 筛选栏 | 组件 | 所有列表页 | 后台 `src/components/common/` |
| `ConfirmAction` 带确认的操作按钮 | 组件 | 禁用、删除、重置密码、下线、转让、移除授权 | 后台 `src/components/common/` |
| `EmptyState` 空态 | 组件 | 所有列表 | 后台 `src/components/common/` |
| `OnceSecretDialog` 只显示一次的密钥 | 组件 | 初始密码、重置后的密码、API Key | 后台 `src/components/common/` |
| `DiffView` 前后对比 | 组件 | 审计详情 | 后台 `src/components/common/` |

现有代码还要补一处：`ProblemDetail` 类型缺 `request_id`，而后端每个错误响应都带这个字段。

### 9.2 后端

| 名称 | 放在 | 说明 |
| --- | --- | --- |
| `Principal`、`current_principal` | `app/iam/service.py` | 替换 `AdminPrincipal`，过渡期保留别名 |
| `require_permission(code)` | 同上 | 路由依赖 |
| `require_resource(type, param, action)` | 同上 | 路由依赖；一个动作都没有时返回 404，有别的动作但没有这个时返回 403 |
| `authorize()` | 同上 | 单次判断，形状对齐 AuthZEN |
| `visible_filter()` | 同上 | 返回 `VisibleScope`，里面是 SQLAlchemy 条件，供列表查询用 |
| `allowed_actions(principal, type, ids)` | 同上 | 批量算出每条资源的 `my_actions`，避免列表逐行查询 |
| `grantable_levels(principal, resource)` | 同上 | 当前用户在这个资源上能授出的等级，给 `LevelSelect` 用 |
| 权限码、角色、动作到等级的映射 | `app/iam/permissions.py` | 唯一出处；生成 OpenAPI 枚举给前端 |
| `RequestContext`（客户端 IP、UA、request_id、trace_id） | `app/core/request_context.py` | 从 iam 里移出来，供审计和限流共用 |
| `AuditWriter`：同事务写、独立事务写、前后值对比、脱敏 | `app/core/audit.py` | 替代 model_hub 里自己包的那层 `_audit` |
| 游标分页的查询助手 | `app/core/pagination.py` | 现在这个文件只有游标的编码和解码；补上按游标查询和封顶计数 |
| CSRF 中间件 | `app/core/middleware.py` | 和现有的请求上下文中间件用同一种写法 |

### 9.3 用测试守住，不靠自觉

- **后端路由**：测试遍历全部路由。`/api/` 下的每个接口要么挂了 `require_*` 依赖，要么在公开白名单里，否则 CI 失败。
- **前端路由**：测试遍历路由表。每条路由要么有 `meta.perm`，要么标了 `meta.public`。`perm` 的类型是生成出来的 `PermissionCode`，写错了编译就不通过。
- **列表查询**：仓储层的列表函数要求传入 `VisibleScope`，这个类型只由 `visible_filter()` 返回，漏传时 mypy 报错。LobeHub 靠每个查询手写 `userId` 条件，已经漏了 4 次。
- **越权回归**：用户 A 用用户 B 的资源 ID 访问，详情、修改、删除都应返回 404，列表里也不能出现这个资源。要断言实际结果，不能只断言「有过滤条件」。
- **文档和代码一致（可选）**：第 3.4 节和第 8 节的表由 `permissions.py` 生成，CI 比对。RAGFlow 的权限文档和代码就对不上过。

---

## 10. 待确认的问题

1. **角色写死还是可配置？**
   - 推荐 v1 写死在代码里，后台的角色页只读展示。Dify 社区版和 LobeHub 也是写死的。前后端只认权限码，以后改成可配置不用动调用方。
   - 是否另加一个只读的「审计员」角色，也一并定一下。
2. **授给部门的权限，下级部门是否继承？** 推荐继承：FastGPT 的部门、Open WebUI 的嵌套用户组都是这样，也符合「授给研发中心，下面各组都能用」的直觉。用祖先关系表实现。
3. **管理员能不能直接看所有资源的内容？**
   - 各家做法不一：Open WebUI 默认能，可以关；MaxKB 能；FastGPT 的团队管理员不能，团队 owner 能；Dify 社区版的 admin 看不到别人设为「仅自己」的知识库。
   - 推荐「能管不能看」：管理员默认有 `*.manage_any`，能列出所有资源、改授权、转让、删除；要看内容（文档、分块、对话记录）得先给自己授权，这一步会留下审计记录。`*.read_any` 默认不给任何角色。
4. **要不要「全员」这个授权对象？谁能授给全员？**
   - 推荐要。「全员可用」的智能体会很常见；Open WebUI 用 `*`，LobeHub 用空的 `user_id` 表示全员。
   - 授给全员影响面大，推荐单独设权限码 `iam.grant.everyone`，默认只有管理员有。
5. **要不要按等保三级来？**
   - 按三级做的话，要加口令复杂度和定期更换、管理员双因素、三员分立（把管理员拆成系统管理员、安全管理员、审计员）。其中前两条和 NIST 的建议正好相反。
   - 推荐先不按三级做，但角色模型里预留审计员，以后拆分时不用改结构。

---

## 附录：出处

**规范与标准**

- [NIST SP 800-63B-4：验证器要求](https://pages.nist.gov/800-63-4/sp800-63b/authenticators)；[会话管理](https://pages.nist.gov/800-63-4/sp800-63b/session)；[认证保证等级](https://pages.nist.gov/800-63-4/sp800-63b/aal)
- [OWASP ASVS 5.0：V6 认证](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x15-V6-Authentication.md)；[V7 会话管理](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x16-V7-Session-Management.md)；[V8 授权](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x17-V8-Authorization.md)；[V16 安全日志](https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x25-V16-Security-Logging-and-Error-Handling.md)
- OWASP 速查表：[授权](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)、[CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)、[密码存储](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)、[日志词表](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Vocabulary_Cheat_Sheet.html)
- [RFC 10017：浏览器端应用的 OAuth 2.0（BCP 212，2026 年 8 月）](https://www.rfc-editor.org/rfc/rfc10017.html)
- [OpenID AuthZEN 授权 API 1.0（2026 年 1 月定稿）](https://openid.net/specs/authorization-api-1_0.html)
- [NIST RBAC 模型](https://csrc.nist.gov/projects/role-based-access-control/faqs)
- 等保 2.0：GB/T 22239—2019《网络安全等级保护基本要求》。条款原文没能在网上直接核到，以[国家标准全文公开系统](https://openstd.samr.gov.cn)上的正式文本为准；要点参考了[安全内参](https://www.secrss.com/articles/12717)和[华为云等保镜像说明](https://support.huaweicloud.com/productdesc-hce/hce_sec_0001.html)
- 《网络安全法》修正：[全国人大常委会关于修改的决定](https://www.news.cn/20251029/bc3a57483dbf4b748c9626c0097ff3b4/c.html)（2026-01-01 施行）

**同类产品**（漏洞公告的链接在 2.3 节）

- Dify：[角色枚举](https://github.com/langgenius/dify/blob/main/api/enums/account.py)、[内置权限点](https://github.com/langgenius/dify/blob/main/api/services/rbac/builtin.py)、[准入装饰器](https://github.com/langgenius/dify/blob/main/api/controllers/console/flask_admission.py)、[知识库访问判定](https://github.com/langgenius/dify/blob/main/api/services/knowledge/dataset_access.py)、[知识库列表过滤](https://github.com/langgenius/dify/blob/main/api/repositories/knowledge/dataset_read_repository.py)、[前端权限工具](https://github.com/langgenius/dify/blob/main/web/utils/permission.ts)、[企业版角色与权限](https://enterprise-docs.dify.ai/en/3.14.x/use/workspace/roles-and-permissions.md)、[企业版审计日志](https://enterprise-docs.dify.ai/en/3.14.x/administer/audit-log.md)
- RAGFlow：[权限类型](https://raw.githubusercontent.com/infiniflow/ragflow/main/internal/permission/types.go)、[策略](https://raw.githubusercontent.com/infiniflow/ragflow/main/internal/permission/policy.go)、[数据集增删改查](https://raw.githubusercontent.com/infiniflow/ragflow/main/internal/service/dataset/crud.go)、[资源共享文档](https://raw.githubusercontent.com/infiniflow/ragflow/main/docs/guides/team/resource_sharing/resource_sharing_and_permissions.md)、[v0.27.3 数据表](https://raw.githubusercontent.com/infiniflow/ragflow/v0.27.3/api/db/db_models.py)、[PR #22830](https://github.com/infiniflow/ragflow/pull/22830)
- FastGPT：[授权表](https://raw.githubusercontent.com/labring/FastGPT/main/packages/dal/db/repos/resourcePermission/mongo/schema.ts)、[权限常量](https://raw.githubusercontent.com/labring/FastGPT/main/packages/global/support/permission/constant.ts)、[授权合并](https://raw.githubusercontent.com/labring/FastGPT/main/packages/service/support/permission/controller.ts)、[授权上限](https://raw.githubusercontent.com/labring/FastGPT/main/projects/app/src/components/support/permission/MemberManager/RoleSelect.tsx)、[成员弹窗](https://raw.githubusercontent.com/labring/FastGPT/main/projects/app/src/components/support/permission/MemberManager/MemberModal.tsx)、[团队角色与权限文档](https://doc.fastgpt.io/guide/workspace/team/team_roles_permissions)、[商业版对比](https://doc.fastgpt.io/en/guide/version/commercial)
- Open WebUI：[授权表](https://raw.githubusercontent.com/open-webui/open-webui/main/backend/open_webui/models/access_grants.py)、[授权过滤](https://raw.githubusercontent.com/open-webui/open-webui/main/backend/open_webui/utils/access_control/__init__.py)、[默认权限配置](https://raw.githubusercontent.com/open-webui/open-webui/main/backend/open_webui/config.py)、[知识库路由](https://raw.githubusercontent.com/open-webui/open-webui/main/backend/open_webui/routers/knowledge.py)、[审计中间件](https://raw.githubusercontent.com/open-webui/open-webui/main/backend/open_webui/utils/audit.py)
- MaxKB：[授权表](https://raw.githubusercontent.com/1Panel-dev/MaxKB/v2/apps/system_manage/models/workspace_user_permission.py)、[权限常量](https://raw.githubusercontent.com/1Panel-dev/MaxKB/v2/apps/common/constants/permission_constants.py)、[权限串的生成](https://raw.githubusercontent.com/1Panel-dev/MaxKB/v2/apps/common/auth/handle/impl/user_token.py)、[操作日志](https://raw.githubusercontent.com/1Panel-dev/MaxKB/v2/apps/common/log/log.py)、[资源授权文档](https://docs.fit2cloud.com/maxkb/v2/user_manual/X-Pack/authorization_resources)
- LobeHub：[RBAC 表](https://raw.githubusercontent.com/lobehub/lobehub/canary/packages/database/src/schemas/rbac.ts)、[权限码](https://raw.githubusercontent.com/lobehub/lobehub/canary/packages/const/src/rbac.ts)、[资源授权表](https://raw.githubusercontent.com/lobehub/lobehub/canary/packages/database/src/schemas/resourcePermission.ts)、[资源权限判定](https://raw.githubusercontent.com/lobehub/lobehub/canary/apps/server/src/services/resourcePermission/index.ts)、[数据隔离条件](https://raw.githubusercontent.com/lobehub/lobehub/canary/packages/database/src/utils/workspace.ts)、[会话配置](https://raw.githubusercontent.com/lobehub/lobehub/canary/src/libs/better-auth/session-options.ts)

**其他参考**

- [OpenFGA Google Drive 示例模型](https://raw.githubusercontent.com/openfga/sample-stores/main/stores/gdrive/model.fga)
- [GitHub 仓库角色](https://docs.github.com/en/organizations/managing-user-access-to-your-organizations-repositories/managing-repository-roles/repository-roles-for-an-organization)；[协作者接口](https://docs.github.com/en/rest/collaborators/collaborators)
- [uvicorn 代理头中间件源码](https://raw.githubusercontent.com/Kludex/uvicorn/main/uvicorn/middleware/proxy_headers.py)
