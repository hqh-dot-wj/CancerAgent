/**
 * 节点登记的汇总：依次导入各节点目录，每个目录的 index.ts 调 registerNode 登记自己。
 * 详情页（异步分包）导入这个模块，节点和 CodeMirror 不进首屏。
 * 用到注册表的地方（可用变量的推导、问题列表的类型名……）在测试里也要先导入它。
 * M2.1 登记开始、智能体、回复、结束四种；其余类型随画布在 M2.2 起登记（admin-agent-v1.md 第 4.3 节）。
 */
import './start';
import './agent';
import './answer';
import './end';
