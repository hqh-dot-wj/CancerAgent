# DSL 共用样例

前后端按同一套规则推导 DSL（docs/design/agent-v1.md 第 21 节、admin-agent-v1.md 第 11.4 节），这里是两边共同的期望，期望都是手算的，不是拿实现的输出生成的；规则变了先改这里。后端 `backend/tests/unit/test_agent_dsl_fixtures.py` 断言校验结果、形状和可用变量与这里完全一致；前端断言本地推导的可用变量、占位符切分、运算符表和默认配置一致，本地即时检查报出的问题是期望的子集。

- `graphs/*.json`：一张图一个文件，`{name, description, limit_bounds, graph, expected}`。`graph` 是补齐了默认值的完整 DSL；`limit_bounds` 是查图上 `limits` 用的范围；`expected.shape` 是 `simple` 或 `custom`；`expected.issues` 是保存草稿时返回的问题（资源校验当作没有问题），每项只列 `code`、`level`、`node_id`、`path`，顺序同接口；`expected.variables` 按节点 id 列出每个节点能用的变量，每项 `{ref: [命名空间, 名字], type, source, trusted}`；带容器的样例另有 `expected.body_variables`，按容器 id 列出容器每轮跑完时取值的引用（`body_ref_sites`：迭代的 `output`，循环的 `updates[].value`、`break_condition`）能用的变量，格式同 `variables`。
- `node-specs.json`：各节点类型在几组典型配置下的出口 `handles`（不含选了失败分支时多出的 `error`）和输出 `outputs`（结束节点的输出类型同所引用的变量，记作 `null`）。
- `default-configs.json`：每种节点的默认配置，即后端配置模型什么都不填时的值，和智能体类型无关。
- `templates.json`：模板占位符的识别样例。`segments` 是切分结果，`{kind: "text", text}` 或 `{kind: "ref", ref, raw}`，相邻的文字合成一段；`refs` 是去重后的引用，按第一次出现的顺序。
- `operators.json`：条件运算符表，每种左边类型能用的运算符（顺序即下拉框的顺序）和右边的类型，`null` 表示没有右边。
- `tool-output-fields.json`：工具节点的 `output_fields` 怎么从操作的输出结构推出来（agent-v1.md 3.3），`{name, output_schema, fields}`。画布选操作、刷新输出时按这条规则算，发布校验按同一条规则比对，对不上报 `TOOL_OUTPUTS_CHANGED`。

可用变量的规则：

- 顺序是 sys、conv（只有对话型）、start，然后按 id 的码点序列出上游节点的输出和容器变量；同一个 id 的节点输出排在容器变量前面。
- 上游沿连线反向求，不看出口名；有一端不在图里的线不算。
- 除开始节点自己以外都能用 start；图里没有开始节点就没有这一组。
- 名字为空的声明不算；同一个命名空间里重名的只留第一个，格式不对的名字照样列出。
- id 是 `sys`、`conv`、`start` 的普通节点不进作用域。
- 选了失败分支（`on_error = fail_branch`）的节点：从它的 `error` 出口走得到的节点（汇合点也算）多 `error_code`、`error_message` 两个变量，类型是 string；只在 `out` 一侧的看不到。
- 代码节点（M3）的输出就是 `outputs` 的声明，类型是声明的类型；类型是文件、名字是保留名的也照样列出，这些问题由取值校验报（executor-v1.md 9.2，样例 `task-code-values`、`chat-code-node`）。
- 智能体节点的输出看运行框架：`agent-loop/2`（M4）比 `agent-loop/1` 多一个 `files`（array[file]），有没有选技能都一样（store-v1.md 10.5）。
- 技能节点（M4）的输出是 `text`、`files`；设了 `output_schema` 时另有 `data`（object），里面的字段不单独列出（store-v1.md 11.1，样例 `task-skill-refs`）。
- 类型跟着引用走的输出按引用推导（agent-v1.md 28.1）：结束节点的输出同所引用的变量；迭代的 `output` 是被收集输出的数组，被收集的是数组或推不出来时为 `null`；聚合 `first` 同第一个引用，`all` 是它的数组，第一个引用是数组时为 `null`。引用推不出类型、引用之间绕成环时也是 `null`。

容器（迭代、循环）的作用域（agent-v1.md 28.1）：

- 节点所在的作用域是它的 `parent_id` 指向的容器；`parent_id` 指向的不是迭代或循环（不存在、别的类型、自己）时按主图上的节点算。上游只沿两端在同一作用域里的连线求：容器的 `body` 连线、跨边界的连线都不算。
- 容器内的节点：同一容器里的上游，加上容器在主图里的上游（失败分支的两个变量按容器是否在 `error` 一侧算）；容器自己的输出不在内。另有一组容器变量，命名空间是容器 id，`source` 为 `container`：迭代是 `item`（`items` 的元素类型，`items` 不是数组时为 `null`）和 `index`（number），循环是 `index` 和各循环变量。
- 容器的 `body_variables`：容器在主图里的上游、容器内的全部节点（选了失败分支的带上 `error_code`、`error_message`）和容器变量。
- 容器外的节点：容器内的节点永远不是它的上游，只能用容器的输出（迭代是 `output`，循环是各循环变量的最终值和 `iterations`）。从容器外引用容器内节点的输出、容器变量报 `REF_NOT_UPSTREAM`，不是 `REF_NOT_FOUND`。
