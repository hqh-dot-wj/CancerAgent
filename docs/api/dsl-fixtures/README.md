# DSL 共用样例

前后端按同一套规则推导 DSL（docs/design/agent-v1.md 第 21 节、admin-agent-v1.md 第 11.4 节），这里是两边共同的期望，期望都是手算的，不是拿实现的输出生成的；规则变了先改这里。后端 `backend/tests/unit/test_agent_dsl_fixtures.py` 断言校验结果、形状和可用变量与这里完全一致；前端断言本地推导的可用变量、占位符切分、运算符表和默认配置一致，本地即时检查报出的问题是期望的子集。

- `graphs/*.json`：一张图一个文件，`{name, description, limit_bounds, graph, expected}`。`graph` 是补齐了默认值的完整 DSL；`limit_bounds` 是查图上 `limits` 用的范围；`expected.shape` 是 `simple` 或 `custom`；`expected.issues` 是保存草稿时返回的问题（资源校验当作没有问题），每项只列 `code`、`level`、`node_id`、`path`，顺序同接口；`expected.variables` 按节点 id 列出每个节点能用的变量，每项 `{ref: [命名空间, 名字], type, source, trusted}`。
- `node-specs.json`：各节点类型在几组典型配置下的出口 `handles`（不含选了失败分支时多出的 `error`）和输出 `outputs`（结束节点的输出类型同所引用的变量，记作 `null`）。
- `default-configs.json`：每种节点的默认配置，即后端配置模型什么都不填时的值，和智能体类型无关。
- `templates.json`：模板占位符的识别样例。`segments` 是切分结果，`{kind: "text", text}` 或 `{kind: "ref", ref, raw}`，相邻的文字合成一段；`refs` 是去重后的引用，按第一次出现的顺序。
- `operators.json`：条件运算符表，每种左边类型能用的运算符（顺序即下拉框的顺序）和右边的类型，`null` 表示没有右边。
- `tool-output-fields.json`：工具节点的 `output_fields` 怎么从操作的输出结构推出来（agent-v1.md 3.3），`{name, output_schema, fields}`。画布选操作、刷新输出时按这条规则算，发布校验按同一条规则比对，对不上报 `TOOL_OUTPUTS_CHANGED`。

可用变量的规则：

- 顺序是 sys、conv（只有对话型）、start，然后按节点 id 的码点序列出上游节点的输出。
- 上游沿连线反向求，不看出口名；有一端不在图里的线不算。
- 除开始节点自己以外都能用 start；图里没有开始节点就没有这一组。
- 名字为空的声明不算；同一个命名空间里重名的只留第一个，格式不对的名字照样列出。
- id 是 `sys`、`conv`、`start` 的普通节点不进作用域。
- M2.1 的样例里没有容器，也没有从 `error` 出口出发的连线。
