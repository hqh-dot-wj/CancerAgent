# 包格式契约

规则的来由见 `docs/design/store-v1.md` 第 3 节，这里只放仓库和平台共用的契约：

| 文件 | 内容 |
| --- | --- |
| `manifest-v1.schema.json` | `manifest.json` 的结构 |
| `catalog-v1.schema.json` | 仓库目录 `catalog/v1/index.json` |
| `revocations-v1.schema.json` | 吊销清单 `revocations/v1/index.json` |
| `vectors/*.json` | 测试向量，仓库和平台的测试都要逐条通过 |

语义规则在 `store/backend/app/packages/rules/` 和 `backend/app/toolhub/packages/rules/` 各有一份，两个目录的内容必须逐字节相同，平台侧有测试比对。改规则时两边一起改，并补上向量。

## 问题

一处问题是 `{code, path, message}`：

- `path` 是包内的文件路径；清单里的位置写成 `manifest.json#` 加 JSON Pointer，如 `manifest.json#/operations/0/entry`；整个包的问题（不是合法的 zip、总大小超限）`path` 是空字符串。不可见字符写成 `\u0001` 这样，超过 1000 个字符的截断；
- `message` 给人看，不进向量，两边可以改措辞；
- 压缩包本身不合规，或者包的大小、条目数、解开后的合计超过上限时，只报这一处，不再往下查；其余情况查完全部规则，最多报 100 处。

| 错误码 | 情况 |
| --- | --- |
| `PACKAGE_ARCHIVE_INVALID` | 不是 zip；本地文件头和中央目录对不上；有重复的文件名；开头、末尾、条目之间有多余数据（声明了长度的注释不算）；多个中央目录结束记录；加密、分卷、ZIP64（结束记录前面像是有 ZIP64 定位记录的也算）；文件名写在扩展字段里；压缩方式不是 stored、deflate；校验和不符 |
| `PACKAGE_TOO_LARGE` | 包、解开后的合计、单个文件、条目数或压缩比超过上限；`manifest.json`、README、`SKILL.md`、图标超过各自的上限 |
| `PACKAGE_PATH_INVALID` | 路径不合规：绝对路径、`..`、`.`、空段、反斜杠、盘符、控制字符等不可见字符、不是 NFC、太深、太长；文件名不是 UTF-8，或者有非 ASCII 字符却没有 UTF-8 标志 |
| `PACKAGE_PATH_DUPLICATE` | 忽略大小写后重名，或者一个路径既是文件又是目录 |
| `PACKAGE_ENTRY_TYPE_NOT_ALLOWED` | 符号链接、设备文件等，不是普通文件和目录；类型和末尾的 `/` 对不上；目录带着内容 |
| `PACKAGE_FILE_TYPE_NOT_ALLOWED` | 扩展名不在名单里、放错了位置、内容和扩展名不符、可执行文件、嵌套的压缩包；Office 文件带宏、嵌入对象，或者引用外部的模板、图片、对象 |
| `PACKAGE_TEXT_NOT_UTF8` | 文本文件不是 UTF-8，或者有 NUL |
| `PACKAGE_UNEXPECTED_FILE` | 根目录下多出来的条目；函数包里有 `skills/`，技能包里有 `src/`；`skills/` 下不是恰好一个目录 |
| `PACKAGE_FILE_MISSING` | 缺 `manifest.json`、`SKILL.md`、清单里写的脚本，或者 `entry` 的模块 |
| `PACKAGE_ICON_INVALID` | 图标不是正方形的 PNG，或者边长超过 2048 像素 |
| `MANIFEST_INVALID` | 清单不合规 |
| `SKILL_INVALID` | `SKILL.md` 不合规 |

技能目录的几种问题报在这些位置：

- 没有 `skills/`：`PACKAGE_FILE_MISSING`，`skills/<skill.name>/SKILL.md`；
- `skills/` 下不是恰好一个目录：`PACKAGE_UNEXPECTED_FILE`，`skills`；
- 目录名和 `skill.name` 不同：`MANIFEST_INVALID`，`manifest.json#/skill/name`；`SKILL.md` 里的 `name` 和目录名比，不同时报 `SKILL_INVALID`。

## 文件

- 文本文件按扩展名认：`.md`、`.py`、`.pyi`、`.typed`、`.json`、`.jsonl`、`.yaml`、`.yml`、`.toml`、`.ini`、`.cfg`、`.txt`、`.rst`、`.csv`、`.tsv`、`.xml`、`.html`、`.htm`、`.css`、`.sql`、`.j2`、`.jinja`、`.jinja2`、`.tmpl`。没有扩展名的只收 `LICENSE`、`NOTICE`。
- 二进制文件的扩展名见 `store-v1.md` 3.5。名单以外的都不收，包括 `.sh`、`.js` 这些别的语言的脚本。
- Office 文件按部件名、`[Content_Types].xml` 和全部关系文件（各部件的 `.rels`）判断，不看正文里的域和公式：
  - 除了超链接（类型以 `/hyperlink` 结尾），关系不能指向文件外面，也就是 `TargetMode` 不是 `Internal`，或者目标是完整的地址；
  - 用自己的模板新建的 Word 文档，会留一条指向本机模板的关系，打包前要在 Word 里把文档模板改回 Normal；
  - 嵌进去的别的文档也算嵌入对象，Word、PowerPoint 的图表通常就嵌着一份 xlsx；
  - 整个包的 Office 文件合起来，部件最多 20000 个，`[Content_Types].xml` 和 `.rels` 解开后最多 16 MiB。
- 不可见字符指 Unicode 类别 Cc、Cf、Zl、Zp、Co、Cs，加上显示出来是空的填充符 U+034F、U+115F、U+1160、U+3164、U+FFA0。
- `manifest.json` 是严格的 JSON：不能有重复的键、`NaN`、`Infinity`、超出范围的数、NUL 和落单的代理字符，嵌套不超过 32 层。
- 清单里内嵌的 schema（`inputSchema`、`outputSchema`、`config`）：属性名和 `enum`、`default` 里的字符串不能有不可见字符，后两处可以有换行和制表符。
- `SKILL.md` 的 frontmatter 是普通的 YAML 映射：不能有锚点、别名、重复的键、合并键 `<<`、类型标签和不可见字符，除了 `metadata` 没有更深的嵌套。`allowed-tools` 是一个字符串，各项用空格隔开。

## 权限摘要与变化

- 摘要值是权限摘要的 JSON 取 SHA-256：键排序、分隔符是 `,` 和 `:`、非 ASCII 字符不转义、UTF-8。
- 两个版本的变化是一个列表，每项 `{kind, change, name, before, after, expanded}`：

| `kind` | `name` | `before`、`after` | `expanded` |
| --- | --- | --- | --- |
| `risk` | `null` | 等级 | 等级升高 |
| `network` | 域名 | `null` | 新增 |
| `subprocess` | `null` | 布尔 | 变成 `true` |
| `timeout` | `null` | 秒 | 变大 |
| `memory` | `null` | MB | 变大 |
| `action` | 操作或脚本名 | `sideEffect`，没有这一项时为 `null` | 新增的有副作用，或者由无变成有 |
| `secret` | 配置项名 | `null` | 恒为 `false` |
| `runtime` | 依赖 | `null` | 恒为 `false` |

- `change` 是 `added`、`removed`、`changed`。`risk`、`subprocess`、`timeout`、`memory` 只有 `changed`；`network`、`secret`、`runtime` 只有 `added`、`removed`。
- 顺序：先按上表的 `kind`，再按 `name`，同名时 `removed` 在前。没变的不列。
- 有一项 `expanded` 为 `true`，就是权限扩大。

## 向量

- `vectors/manifests.json`：`manifest`（或者原文 `raw`）→ `issues`；合规的另有 `risk`、`permissions`、`permissionsSha256`。只查清单自己，不查它引用的文件。
- `vectors/skills.json`：`SKILL.md` 的 `content` 和目录名 `directory` → `issues`。
- `vectors/archives.json`：压缩包的条目 → `issues`。条目用 `text`、`base64` 或 `fill`（`{byte, count}`）给内容，`mode` 是 Unix 权限和类型（八进制字符串）；`tamper` 说明打包以后再改哪里：
  - `trailing-data`：末尾追加几个字节；
  - `local-name-mismatch`：把第一个条目的本地文件头里的文件名改一个字母；
  - `duplicate-entry`：把第一个条目再写一遍；
  - `declared-size`：把第一个条目在中央目录里声明的解压后大小改成 1 GiB；
  - `encrypted-flag`：把第一个条目的加密标志位置 1；
  - `zip64-locator`：把最后一个条目在中央目录里的注释换成 ZIP64 定位记录的签名（`PK\x06\x07`）加 16 个零字节，它就紧挨在结束记录前面；
  - `not-a-zip`：内容换成普通文本。
  - 两份 docx 是手工拼的最小文件，用 `base64` 给：`office-external-template` 引用了模板 `https://templates.test/report.dotx`，`office-hyperlink-ok` 只有一个外部的超链接。
- `vectors/permissions.json`：两份权限摘要 → `changes`、`expanded`。

向量里的 `issues` 只有 `code` 和 `path`，按出现的集合比较，不比顺序。
