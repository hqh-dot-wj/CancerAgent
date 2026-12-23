# executor 共用样例

## 脱敏：`redaction.json`

executor 和 backend 各写一份脱敏（docs/design/executor-v1.md 第 7 节），不共享代码，都要和这里的样例完全一致：executor 在返回前做第一道，backend 在写执行详情、日志和交给模型之前做第二道。样例里的密钥都是编出来的测试值。规则变了先改这里。

文件里有三组：

- `variant_cases`：`{name, secret, variants}`，一个密钥生成的全部变体，`variants` 按码点升序、去重；
- `text_cases`：`{name, secrets, input, expected}`，对一段文本脱敏；
- `json_cases`：`{name, secrets, input, expected}`，对一个 JSON 值脱敏，比较时按解析后的值比，不比键的顺序。

另有 `marker`（`[已脱敏]`）和 `min_variant_length`（8）两项。

### 变体

对密钥本身，以及 `str.splitlines()` 切出的每一行，分别生成下面这些写法。`data` 是它的 UTF-8 字节：

| 写法 | Python 里的写法 |
| --- | --- |
| 原文 | `value` |
| JSON 转义 | `json.dumps(value, ensure_ascii=True)[1:-1]`、`json.dumps(value, ensure_ascii=False)[1:-1]` |
| `repr` 转义 | `repr(value)[1:-1]` |
| URL 编码 | `urllib.parse.quote(value)`、`urllib.parse.quote_plus(value)`，都用默认参数 |
| HTML 转义 | `html.escape(value)` |
| hex | `data.hex()`、`data.hex().upper()` |
| base64 | 标准和 URL 安全两种字母表，各取 4 个：整段编码（带 `=` 补齐）；再对 k = 0、1、2，编码 `b"\0" * k + data`，取下标 `[(8k + 5) // 6, (8(k + n)) // 6)` 那一段，n 是 `len(data)` |

base64 那一段只含完全由密钥决定的字符：前面掺了补位字节的、后面和后续数据拼在同一个字符里的都去掉。这样密钥在一大段 base64 里从哪个字节开始，都能认出来。

短于 8 个字符的变体丢掉，按 Python 的 `len` 算。这条是按变体算的：短密钥的原文不替换，它的 hex、base64 写法够长时照样替换（样例 `short`、`short_secret_not_redacted`）。短于 8 个字符的密钥在配置时就被拒绝（10.4），这里只是兜底。

### 替换

1. 本次全部密钥的变体放在一起。在文本里找出每个变体的每一处出现，可以重叠；
2. 按起点排序后合并区间：后一段的起点不大于前一段的终点（重叠或首尾相接）就并成一段；
3. 每段换成一个 `[已脱敏]`，不暴露原值的长度。

JSON 值：对每个字符串脱敏，对象的键也算；数字、布尔、null 原样不动（样例 `numbers_untouched`）。两个键脱敏后相同时，后出现的覆盖先出现的（样例 `key_collision_later_wins`）。

### 什么时候做

- 先脱敏，后截断：stdout、stderr 的预览（64 KiB）、traceback（8 KiB）、错误信息（2000 个字符）都是脱敏之后再截。在截断处断开的密钥也不会露出前半段；
- executor 的名单是本次的全部密钥值和出网令牌；backend 的名单是本次发出去的密钥值；
- 只防无意的泄露：双重 base64、逐字符打印、经网络外传都挡不住，第 13 节列为接受的风险。

期望值逐条核对过：`text_cases` 里每个 `input` 怎么构造的、哪一段被换掉，都能从名字和上面的规则直接看出来。
