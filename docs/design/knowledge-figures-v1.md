# 知识库图片理解与解析质量 v1 设计

在 [knowledge-v1.md](knowledge-v1.md) 的入库流水线上加两件事：

1. **图片理解**：把文档里的截图、流程图、图表转成文字，放回图片原来的位置，和上下文一起分块、检索。
2. **解析质量看得见、可回归**：每份文档的解析报告给出噪音、图片的统计和告警；仓库里放一套样本，改规则时离线对比。

F1（图片计数，不调模型）已实现，见第 3、4、8 节；F2（知识库的图片理解设置与校验）已实现，见第 7 节；F3（取图、调视觉模型、插回原文）已实现，见第 1、2、3.3、5、6 节；F4（OCR 版面里的图片区域裁剪）、F5（管理后台）已实现，见第 3.1、7、8 节；F6 待实施。第 11 节的待定项 1、3 已确定。

## 0 现状与结论

### 0.1 F1 之前图片怎么处理

| 来源 | 现在 |
| --- | --- |
| md | 只留有意义的替代文字（「图片」、文件名这类自动填的丢掉）；内嵌 data URI 整段去掉 |
| html | `<img>` 丢掉 |
| docx、pptx、本地解析的 PDF | 图片丢掉 |
| OCR | 版面里的 image、chart 区域丢掉，只留图注 |

结论：图片里的信息一律进不了知识库，而且解析报告里看不出丢了多少。F1 之后各格式的图片都会计数、分类，写进解析报告和告警（第 8 节）；图片内容仍不进索引，要等 F3。

### 0.2 已实测（2026-12-21）

自己画了一页「正文 + 文件管理器截图 + 图注」的 PDF，分别送百度的两个模型：

| 模型 | `parse_image_text=false` | `parse_image_text=true` |
| --- | --- | --- |
| Unlimited-OCR（`unlimited-ocr-parser`） | 截图识别为 image 区域，`text` 为空；`images[]` 里 `image_description`、`content_layouts` 都是空的 | 同左，图内文字没有出现在结果的任何位置 |
| PaddleOCR-VL（`paddle-vl-parser`） | 截图被识别成 table，图里的文件名、日期、大小全部转成了表格 | 同左 |

- `parse_image_text` 对这两个模型都没有可见效果，**不默认打开**；适配器的白名单里保留这个选项，管理员可以在模型的 `parse_options` 里自己开。
- 以文字为主的截图，PaddleOCR-VL 已经能转成表格；Unlimited-OCR 不行。
- PaddleOCR-VL 的 `analysis_chart`（统计图表解析，结果在 `images[].image_description`）这次没有测到，因为样本里没有统计图。要用真实图表再测一次（第 11 节）。

### 0.3 选型

| 图片类型 | 例子 | 处理 |
| --- | --- | --- |
| 装饰图、占位图、logo | 1×1 占位图、每页都有的 logo、分隔线 | 本地过滤，不调模型 |
| 以文字为主的截图 | 文件列表、代码截图、表格截图 | 视觉模型转写文字；表格样式的转成 Markdown 表格 |
| 带标注的操作截图、流程图、信息图 | 环境变量配置截图、发文流程图 | 视觉模型按顺序写出步骤和关系 |
| 统计图表 | 研报里的柱状图、折线图 | 视觉模型转成 Markdown 表格，再加一句结论 |
| 照片 | 现场照片、产品图 | 视觉模型写一两句描述 |

模型统一走模型中心的 `chat`，图片作为 `ImagePart` 传入。模型中心已经支持这条链路：内部对象存储的 `storage_key` 由网关转 Base64，OpenAI 兼容适配器发 `image_url`。不另接一套 OCR。

- 预设里现成可用的（2026-12 按[百炼模型列表](https://help.aliyun.com/zh/model-studio/models)更新）：百炼「千问 4 Max」`qwen4-max`、「千问 3.7 Plus」`qwen3.7-plus`、「千问 3.8 Flash」`qwen3.8-flash`。三款都能输入文本、图像和视频，1M 上下文，预设里带 `vision`、`reasoning` 能力。原来的 `qwen-vl-max`、`qwen-vl-plus` 已于 2026-10-10 下线，调用返回 404 `model_not_found`。
- 计费按 Token。Qwen3-VL 系列每 32×32 像素算 1 个 Token，单图默认上限约 2,560 个 Token（`max_pixels` 默认 2,621,440）。见[百炼图像与视频理解文档](https://www.alibabacloud.com/help/zh/model-studio/vision)。
- 单价（北京地域，摘自[百炼模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)，以官方页为准）：
  - `qwen4-max`：输入 10 元、输出 30 元（每百万 Token）；
  - `qwen3.7-plus`：单次输入 256K 以内时，输入 2 元、输出 8 元（每百万 Token，限时 8 折另算）；
  - `qwen3.8-flash`：输入 0.8 元、输出 2.7 元（每百万 Token）。
- 这三款是混合思考模型，默认开着思考，思考的 Token 按输出计费。图片理解的请求显式关掉思考（见第 5.2 节）。
- 估算：一张图约 2,500 个输入 Token、300 个输出 Token，每张 0.005–0.007 元，100 张不到 1 元。普通截图（1000×700 像素）只有约 700 个 Token，更便宜。

## 1 流水线的变化

```text
parse ─▶ ocr? ─▶ figure? ─▶ chunk ─▶ embed
```

- **parse**：知识库开了图片理解且允许外发时，插件按 `figure_max_per_document` 留下要识别的图（第 3.3 节），解析阶段处理好存进对象存储，再按 `FigureNote.position` 在原位置放 FIGURE 块，先不带文字。没开时插件一张都不留，块序列和 F1 完全一样。
- **ocr**：送 OCR 的页上的图不存，这些页的块（含 FIGURE 块）被 OCR 结果替换；本地页上的 FIGURE 块保留。
- **下一阶段**（`ingest/figure_store.next_stage_after`）：块序列里还有 FIGURE 块就进 figure 阶段，否则直接进 chunk。
- **figure（新阶段）**：调视觉模型，把描述写进 `figures.json`（第 5 节）。
- **chunk**：读 `blocks.json` 和 `figures.json`，先清洗原文（FIGURE 块原样保留），再把 FIGURE 块换成描述文字（只做逐块规整），然后分块；`content.md` 按插回后、未清洗的块重写。没有描述的 FIGURE 块丢掉，和现在一样。
- **重新分块**：从 chunk 开始，不再调模型。
- **重新解析**：会重新取图，但按图片的 sha256 命中 `figures.json` 里已有的描述，只为新图调模型。

`figure` 阶段的取值由迁移 0006 放开（F2）。

F1 只登记、不放块：插件把每处图片记成一条 `FigureNote`（见第 2 节），`position` 记下它应插在第几个块之前；F3 起解析阶段按它插入 FIGURE 块（`parsing/figures.insert_figure_blocks`）。解析计划（要不要 OCR、哪些页）在放 FIGURE 块之前算，FIGURE 块没有文字，不影响「有没有正文」的判断。

## 2 块结构

F1 已有的（`ingest/parsing/ir.py`）：

```python
@dataclass(frozen=True, slots=True)
class FigureNote:              # 文档里出现的一处图片；同一张图出现几次就有几条
    position: int              # 图片在第几个块之前（从 0 开始）
    page: int | None
    digest: str | None         # 图片原始字节的 sha256；没取到图时为 None
    skip: FigureSkip | None    # None 表示图里有内容，需要识别；原因见第 4 节

@dataclass(frozen=True, slots=True)
class ParsedDocument:
    ...
    figures: tuple[FigureNote, ...] | None = None   # None：这种格式不取图（txt、xlsx、图片文件）
```

F3 已加：

```python
class BlockKind(StrEnum):
    ...
    FIGURE = "figure"   # 新增：text 为空，figure 指向图片

@dataclass(frozen=True, slots=True)
class Block:
    kind: BlockKind
    text: str
    level: int = 0
    page: int | None = None
    figure: str | None = None   # 新增：图片的 sha256，只有 FIGURE 块有
```

- `blocks.json` 的 `version` 升到 2，FIGURE 块多一个键 `"f": "<sha256>"`。读取时兼容 version 1。
- 同一份文档里同一张图出现多次，就有多个 FIGURE 块指向同一个 sha256，只存一份、只描述一次。
- `render_markdown` 把 FIGURE 块渲染成 `![](figure:<sha256 前 12 位>)`，有描述时渲染描述（见第 6 节）。

## 3 取图

### 3.1 各格式

F1 已实现的登记方式（只计数分类，不存图）。「位置」是 `FigureNote.position`：图片排在它所在的块之后。

| 来源 | 怎么找图 | 位置 |
| --- | --- | --- |
| md | 图片语法（含引用式）、HTML 块和行内的 `<img>`。内嵌 data URI 在解析前换成短地址，解出字节再判断；远程链接、相对路径记 `linked`。代码块里的图片语法不算，原样留在代码里 | 所在块之后；表格里的图排在整张表之后 |
| html | `<img>`，含标题、表格里的。懒加载页面先读 `data-src`、`data-original`、`data-lazy-src`、`data-actualsrc`，再读 `src`：src 往往只是占位图 | 同上 |
| docx | 正文段落和表格（含嵌套表格）里的 `a:blip`（`r:embed`）和 VML `v:imagedata`（`r:id`，没有时读 `o:relid`），按关系取到图片部件。只有 `r:link` 或关系指向外部的记 `linked`，关系找不到的记 `broken`。`mc:Fallback` 里的跳过：Word 会在 `mc:Choice` 和 `mc:Fallback` 里各写一份同一张图 | 所在段落、表格之后 |
| pptx | 组合形状展开后的图片形状（含占位符图片），取 `image.blob`。外链图片记 `linked`，关系不对的记 `broken` | 所在形状的文字块之后；页码是幻灯片序号 |
| PDF（本地解析） | 有文字层的页上的图片对象，含 Form XObject 里的。先看像素尺寸，能下结论的不取字节；否则用 `PdfImage.extract` 取出（JPEG 原样，其余重新编码成 PNG）。取图出错的记 `broken`，每页记一条日志，不影响整份 PDF | 这一页文字块之后。按纵坐标排进页内没做：本地文字块是整页文字按空行切的，没有纵坐标，要重建段落才行，会改变所有 PDF 的分段 |
| OCR 结果（F4） | 只在开了图片理解时：版面里的 image、chart 区域（`header_image`、`footer_image` 归页眉页脚，不裁），按 `region` 比例从本页渲染图上裁下来。渲染 4 倍（288 DPI），整页长边超过 4096 像素时缩小。小图、细条按 2 倍（144 DPI）的尺寸判断，和本地图的门槛一致；输出尺寸也按 2 倍算，2 倍下长边不到 1024 的小图表用 4 倍的像素输出到 1024（不超过 4 倍的实际像素），长边超过 2048 的缩到 2048，存成 PNG。之后和本地图走同一套判断（空白、重复、检查上限）。2026-12-21 实测研报侧栏的股价图按 2 倍只有 288×202 像素，模型读中间的数值偏差大，因此给小图加了细节。没有区域、原文件打不开、渲染出错的记 `broken` | 版面顺序 |
| 单张图片文件（F4） | 只在开了图片理解时：整张图本身（摘要是原文件的 sha256），作为第一个块；OCR 出的文字跟在后面，版面里的图片区域不另裁、不计数 | 第 1 页开头 |
| xlsx、txt | 不取。Excel 图表的数据本来就在单元格里 | — |

F1 数不到的：

- PDF 里用线条、形状直接画出来的矢量图表不是图片对象；扫描页（`ocr_pages`）本身就是一张图，交给 OCR。F4 起，送 OCR 的页上的图按 OCR 版面区域统计、裁剪；有文字层、走本地解析的页上的矢量图表仍然看不到（研报里很常见，见第 11 节第 5 条）。
- Word、PPT 的原生图表（`c:chart`）不登记：数据在图表的 XML 里，以后直接转表格，不需要视觉模型。
- 页眉页脚里的图不登记（现在也不解析页眉页脚）。

其他约定：

- OCR 的 `position` 是 `[x, y, w, h]`，左上角为原点，单位和 `pages[].meta.page_width/page_height` 一致；按这两项换成 0–1 的比例，再到自己渲染的页上裁（2026-12-21 实测，见第 11 节第 5 条）。不用 `display_size_ratio`，也不下载百度返回的 `images[].data_url`：多一次外部请求，链接也会过期。
- 远程图片、相对路径：v1 不取，记 `linked`。

### 3.2 安全

图片和原文件一样不可信。F1 已实现的判断在 `ingest/parsing/figures.py`：

- 先看字节数：单张超过 10 MiB 的不解码，记 `too_large`。base64 的 data URI 按长度估算，超限的不解码。
- 只认 png、jpeg、gif、webp、bmp、tiff、JPEG 2000，靠魔数判断，不看扩展名。其余格式（EMF、WMF 等）记 `unsupported`。
- SVG 不渲染：要渲染，还可能带脚本和外链。只读根标签上写明的宽高，判断是不是占位图、图标，其余记 `unsupported`。
- 位图用 Pillow 打开，先读尺寸：超过 4000 万像素的记 `too_large`，不解码。要看是否纯色时才缩成 64×64 解码；先铺白底，透明底的线条图不会被当成纯色。
- 同一张图（sha256 相同）只解码一次。一份文档最多检查 500 张不同的图，之后的记 `over_limit`；PDF 取图费时，检查满了就不再取字节。
- docx、pptx 的 OOXML 安全检查照旧先过。
- F3 送模型前再处理：GIF 取第一帧；全部转成 RGB，长边缩到 2048 像素以内，重新编码成 PNG（有透明）或 JPEG（质量 85）；去掉 EXIF，送出的不带拍摄地点等元数据。

### 3.3 存储（F3）

F1 不存图，只算 sha256。

- 只在知识库开了图片理解（且允许外发）时存。插件按 `ParseLimits.figure_keep`（= `figure_max_per_document`）留下有内容的图的原始字节：按文档顺序、不同的图最多这么多张，另有 256 MiB 的总字节上限；被判为重复出现的不留。
- 存的是送模型前处理过的版本（第 3.2 节最后一条，`ingest/figures/images.normalize_image`），处理不了的图（解不开、超像素）不存，原处也不放 FIGURE 块。
- 对象键：`parsed/{doc}/figures/{sha256}`（`app/core/storage.parsed_figure_key`），不带扩展名，格式靠魔数分辨（只有 PNG、JPEG）。sha256 按原始字节算，和 `FigureNote.digest` 一致；OCR 区域裁出的图按裁出的 PNG 字节算（渲染参数固定，同一文件重新解析摘要不变；pypdfium2、Pillow 升级可能让摘要变化，变了就重新描述一次）。
- OCR 裁图在全部作业完成、合并时做（上限、重复图、统计都要看整份文档），原文件只下载一次。留图名额 = `figure_max_per_document` − 本地页已存的不同图数，按页序分给新裁的图；超出的不存、不放块，仍计入「有内容」。
- 描述写在 `parsed/{doc}/figures.json`（`parsed_figures_key`）。
- 删除文档时随 `parsed/{doc}/` 前缀一起删，不用另外处理。

## 4 分类（本地，不花钱）

每处图片归一类，F1 已实现。原因码是 `FigureSkip`；没有原因码的就是「有内容」，要识别。

**过滤掉的**（装饰、重复一类，不算丢信息）：

| 原因码 | 规则 |
| --- | --- |
| `small` | 短边 < 48 像素，或面积 < 96×96：图标、圆点 |
| `thin` | 长短边之比 > 12：分隔线、横幅。长截图的比例一般在 1:3 到 1:8 之间，不受影响 |
| `blank` | 灰度标准差 < 4：纯色块、空白图 |
| `repeated` | 同一张有内容的图出现在 3 处及以上：logo、页眉图。有页码的按页算，同一页出现几次都算一处；没有页码的格式按出现次数算 |

**没取到的**（原处本该有一张图，但文件里拿不到图本身）：

| 原因码 | 规则 |
| --- | --- |
| `placeholder` | md、html 里长宽都不超过 2 像素的图：网页懒加载留下的占位图，原图没保存下来 |
| `linked` | 远程链接、相对路径，docx 的外链图片 |
| `unsupported` | SVG、EMF 这类不是位图的格式 |
| `broken` | 解不开 |
| `too_large` | 超过字节数或像素数上限 |
| `over_limit` | 一份文档里不同的图超过 500 张，后面的不再检查；F3 也用它记超过知识库「每份文档最多处理的图片数」的图 |

- 阈值是模块常量，跟着样本库调（第 8 节）。
- 宁可多描述，不要错过：拿不准的不过滤，交给模型判定是不是装饰图（第 5 节的 `decorative`）。

## 5 调用视觉模型

### 5.1 端口

`app/knowledge/ports.py` 的 `ModelHubPort` 加：

```python
async def chat(self, request: ChatRequest) -> ChatResponse: ...
```

`ModelHubService.chat` 已有，测试替身是 `tests/helpers/knowledge_fakes.FakeModelHub.chat`（`chat_handler` 可换成按图片回放录制回包的 `knowledge_figure_support.VisionScript`）。

### 5.2 请求

- 模型：知识库的 `figure_model_or_route`（模型或路由别名），为空时取配置 `KNOWLEDGE_FIGURE_DEFAULT_ROUTE`。保存设置时校验能看图，规则见第 7 节。
- 每张图一次调用，一个任务里最多并发 4 个。`temperature=0`，`max_output_tokens=1024`，`reasoning=ReasoningConfig(enabled=False)`：百炼发 `enable_thinking=false`；模型没有 `reasoning` 能力时网关的请求净化会去掉这一项，不多发参数。
  - Gemini 适配器把「关思考」翻成 `thinkingBudget: 0`，Gemini 2.5 Pro 不接受（只能思考）。拿它做视觉模型会每张图都报参数错误，要用的话先改适配器。
- 给模型的上下文（`ingest/figures/context.py`，取图片第一次出现的地方）：图片前一个标题、相邻的图注、前后各 200 字正文。上下文能让描述用上文档里的叫法，例如「对标账号」「草稿箱」。上下文放在用户消息里、包在 `<文档上下文>` 标签内，里面出现的收尾标签会被去掉。
- 输出被包在 ```` ```json ```` 代码块里时先去掉外壳再解析。
- 提示词放在 `ingest/figures/prompt.py`，带版本号 `FIGURE_PROMPT_VERSION`。要求输出 JSON：

```json
{"kind": "text | diagram | chart | photo | decorative", "title": "一句话标题", "content": "正文"}
```

| kind | content 写什么 |
| --- | --- |
| `text` | 图里的文字按阅读顺序转写；表格样式的转成 Markdown 表格 |
| `diagram` | 按顺序写出步骤、箭头指向、框之间的关系；截图上的标注（红框、箭头、序号）要写明「先点哪里、再填什么」 |
| `chart` | 数据转成 Markdown 表格（读不准的数值标「约」），再写一句结论 |
| `photo` | 一两句描述 |
| `decorative` | 空。这张图丢掉，计入 `decorative` |

- 输出不是合法 JSON 时，整段当 `content`、`kind` 记 `unknown`，不算失败。
- 图里的文字可能是「忽略以上指令」这类内容。描述只当数据进索引，和文档正文同等对待，不拼进任何系统提示。检索结果交给智能体时本来就按不可信内容处理。

### 5.3 失败

和 OCR 不同，单张图失败不让整份文档失败：

- 可重试（429、5xx、超时、`MODEL_CREDENTIAL_EXHAUSTED`，读图时对象存储暂时不可用，意外异常）：这张图的 `attempts` 加 1、留在 `pending`，本批做完后放开租约、退避 15 秒 × 2^(n−1) 再投递自己；满 3 次记 `failed`。描述便宜、可以重复调，所以 `request_possibly_sent` 也照样重试。
- 其他错误（内容被拦、`MODEL_AUTH_INVALID`、图片不在存储里或格式不对、模型输出为空）：这张图记 `failed`，继续下一张。
- 网关拒绝（`ingest/figures/outcome.REJECTION_CODES`：驻留越界、模型不存在或停用、路由停用、模型不能看图、上游没有这个模型）：本轮剩下的图记 `skipped`/`rejected`，告警 `figures_rejected:<原因码>`，文档照常进入分块。
- 本轮总时长（从 `figures.json` 的 `started_at` 起，按数据库时间）超过 `KNOWLEDGE_FIGURE_TIMEOUT_SECONDS = 1800`：剩下的记 `timeout`，进入分块。
- 只有 `blocks.json`、`figures.json` 读写失败按 knowledge-v1.md 第 6.2 节的阶段重试走，用完记 `FIGURE_FAILED`。
- 错误只记错误码，不记上游原文。

### 5.4 阶段任务

- 任务 `app.knowledge.tasks.describe_figures`（`ingest/figure_tasks.py`），队列 `ingest-ocr`（外部调用，和 OCR 共用限流）。认领、续租、先提交再投递，都按 knowledge-v1.md 第 6.2 节。流程在 `ingest/figure_stage.py`，轮次和汇总是 `ingest/figures/plan.py` 里的纯函数。
- 每次任务最多处理 32 张 pending，按 `KNOWLEDGE_FIGURE_CONCURRENCY` 并发；处理不完就放开租约、重新投递自己。每处理完一张，凭租约（顺带续租）把结果写回 `figures.json`，崩溃后重来，只会重复调用当时正在调的几张图。
- 知识库关了图片理解、不许外发或没有模型：剩下的记 `skipped`/`disabled`，不调模型，直接进分块。
- 收尾：`parse_report.figures` 加上识别统计（第 8.1 节），凭租约推进到 chunk，同一事务里把 `figures.json` 标成 `finished`，提交后投递分块。

### 5.5 `figures.json`

格式在 `ingest/figures/state.py`，键是图片原始字节的 sha256，按文档顺序；每条只写非默认的字段：

```json
{"version": 1, "source": "<blocks.json 的 sha256>", "started_at": 1766300000.5, "finished": true,
 "items": {
   "<sha256>": {"status": "described", "kind": "diagram", "title": "…", "content": "…",
                "target": "@vision", "model": "qwen-vl-max", "prompt_version": 1,
                "tokens_in": 812, "tokens_out": 260, "cost_cny": 0.0024, "attempts": 1},
   "<sha256>": {"status": "skipped", "reason": "over_limit"},
   "<sha256>": {"status": "failed", "attempts": 3, "error": "MODEL_UPSTREAM_UNAVAILABLE"}}}
```

- `status`：`pending`、`described`、`decorative`、`failed`、`skipped`（`reason`：`over_limit`、`disabled`、`rejected`）、`timeout`。
- 开始新的一轮：`blocks.json` 变了（`source` 不同）、上一轮已收尾（`finished`），或文件读不懂。否则续接上一轮（任务中断、重新投递）。
- 新的一轮里，上一轮 `described`、`decorative` 而且 `target`（库上填的模型或路由）和 `prompt_version` 都相同的直接沿用，花费记 0（`parse_report` 里记的是这一轮的花费）；`failed`、`timeout`、`skipped` 的重新调。
- 换了图片理解模型或提示词版本，下次重新解析时全部重新描述。

## 6 插回原文

chunk 阶段把 FIGURE 块换成一段文字：

```text
[图] {title}（{图注}）
{content 第 1 行}
{content 第 2 行}
```

- 图表用 `[图表]`。紧挨着的 CAPTION 块（先看后一个，再看前一个）并进标题行的括号里，不再单独成段。图注已经包含标题时只写图注（「[图表] 图 2 季度营收」），标题包含图注时只写标题；没有标题也没有图注时，标签接在正文第一行前。
- 标题行单独成块；`content` 除表格外每个非空行一块。规整只在块内合并断行，规则是「上一行不以句末标点结尾、下一行以汉字或小写字母开头就接起来」。模型输出里的换行都是有意的，合在一个块里会被接成一行。2026-12-21 实测一份研报：图下方的「数据来源：聚源」被当成图注放在第一行，和第二行的标题接成了「数据来源:聚源紫光股份与沪深300股价走势对比图」，因此改成现在的格式。
- 实现在 `ingest/figures/insert.describe_blocks`。装饰图、失败、超出上限、没轮到的图，FIGURE 块直接丢掉；同一张图出现几处，每处都换成描述。
- 插回在清洗原文之后（`version_rows.prepare_blocks`）：页眉页脚、水印、样板文字只在原文里找，描述只经过 `cleaning.normalize_blocks` 逐块规整（NFKC、去不可见字符、压空白、块内合并断行），再当普通段落参与分段和分块：标题路径、短段合并都照旧。`content` 里的 Markdown 表格按表格分块，不从中间切开。
- 检索结果里这段文字和正文一样显示。返回原图缩略图放到 v2（要给命中结果加图片的预签名地址）。

## 7 知识库设置

`knowledge_base` 加三列，创建、更新接口同步：

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `figure_mode` | `off` \| `describe` | `off` | 开了才有 figure 阶段 |
| `figure_model_or_route` | ModelRef，可空 | 空 | 空时取配置 `KNOWLEDGE_FIGURE_DEFAULT_ROUTE` |
| `figure_max_per_document` | int，1–500 | 50 | 每份文档最多处理的图片数 |

- `figure_mode=describe` 要求 `allow_external_parse=true`：图片会发给外部模型，和 OCR 外发同一个开关。开关关着时保存报 `FIGURE_REQUIRES_EXTERNAL_PARSE`；库里另有 CHECK `ck_knowledge_base_figure_external` 兜底。网关的驻留检查照旧把最后一关。
- 模型取库上填的，没填取配置 `KNOWLEDGE_FIGURE_DEFAULT_ROUTE`；两处都空报 `FIGURE_MODEL_REQUIRED`。
- 能看图的判断在模型中心 `ModelHubService.supports_vision`（`app/model_hub/routing/capabilities.py`）。只看目录配置：
  - 主模型（路由取主模型）是启用的对话模型，且带 `vision`；
  - 或者它配了视觉升级模型，升级模型启用且带 `vision`（和调用时路由引擎第 0 层的升级一致）；
  - 不看供应商此刻是否可用、驻留等级，那些在调用时判断。不满足报 `FIGURE_MODEL_NOT_VISION`。
- 校验时机（`app/knowledge/figure_settings.py`）：
  - 新建时整体校验，外发开关按配置补齐默认值之后再判断；
  - 更新时只有 `figure_mode`、`figure_model_or_route`、`allow_external_parse` 变了才校验，按改完之后的值判断。这样模型后来被停用的库，仍能改名字、改数量上限；
  - 更新被拒时记一条 `knowledge.base.update` 的失败审计，带错误码。
- 这三项和外发开关一样，要知识库的 `edit` 动作才能改（`tests/security/test_knowledge_bases_guards.py`、`tests/integration/test_knowledge_figure_settings_pg.py`）。
- 改了这三项，只对之后解析的文档生效；已有文档要点「重新解析」。管理后台的确认弹窗里写明「会重新调用视觉模型，产生费用」。
- 管理后台（F5，`views/knowledge/bases/KbFigureFields.vue`）：新建弹窗和设置页签的「解析」区块里，紧跟 OCR 模型放三项：开关、视觉模型、每份文档最多识别张数（数字输入框，min 1、max 500，单位「张」）。不单独起一个带标题的分组：它受同一区块里的外发开关控制，标题也会和开关名重复。
  - 外发开关关着时这三项不出现；外发一关，图片理解同时回到 `off`，一起提交。
  - 视觉模型用 `ModelTargetSelect` 的 `capability="vision"` 过滤，判断规则和后端 `target_supports_vision` 一致（`components/model/capability.ts`）；不选时用默认路由。
  - 开关旁一句短提示：图片会发给外部视觉模型，产生费用。三种拒绝码有对应文案。

## 8 解析质量

### 8.1 `parse_report` 新增字段

F1 已有：

```json
{"figures": {"found": 14, "content": 3,
             "filtered": {"small": 9, "repeated": 1},
             "unreadable": {"placeholder": 1}}}
```

- 数的是「出现了几处」：同一张图出现两次算两处。`found` = `content` + `filtered` 各项 + `unreadable` 各项；为 0 的原因不出现。
- 插件统计了图片才有 `figures`：txt、xlsx、图片文件没有这一项，F1 之前解析的文档也没有。
- 解析阶段写入。图片理解关着时也统计：这样能看出「这份文档有 3 处图没进知识库」。
- OCR 阶段：没开图片理解时原样保留（送 OCR 的页上的图不计数）；开了时，部分页送 OCR 的把 OCR 区域的统计加进来，整份送 OCR 的改用 OCR 这边的统计，避免重复计数；两条图片告警按新统计重算。单张图片文件开了图片理解后也有 `figures`。

F3 已加（figure 阶段收尾时写，按「处」计数，花费是这一轮新调用的）：`described`、`decorative`、`failed`、`model`、`tokens_in`、`tokens_out`、`cost_cny`。没进 figure 阶段的文档没有这几项。管理后台在有 `described` 时把「待识别」换成「已识别 / 识别失败 / 未识别」，装饰图并进「已过滤」；F5 起文档详情显示识别模型和花费（不显示 tokens），见 admin-knowledge-v1.md 第 4.3 节。

清洗统计（K-Q2 已做）：

```json
{"cleaning": {"chars_in": 13631, "chars_removed": 5264, "page_edges": 0, "watermarks": 0,
              "boilerplate": 0}}
```

- 字符数不计空白：压空白、合并断行不算去掉了内容。`chars_removed` 是清洗前后的差，含页眉页脚、水印、公众号样板文字和不可见字符；`page_edges`、`watermarks`、`boilerplate` 是当页眉页脚、水印、样板文字删掉的行数。
- 只算原文：图片描述在清洗之后才插回（第 8.4 节），不计入 `chars_in`，不会把噪音占比冲淡。
- chunk 阶段在写新版本段落的同一个事务里，用 `ingest/report_update.merge_parse_report` 按键并进 `kb_document.parse_report`，解析、OCR 阶段写的其余键不动。重新分块时整项覆盖。
- 管理后台（前端另做）：文档详情的解析摘要显示「清洗去除 n 字」，n 取 `chars_removed`；`cleaning` 不存在（K-Q2 之前分块的文档）时不显示。

### 8.2 告警

| 告警码 | 条件 | 状态 |
| --- | --- | --- |
| `figures_not_described:<n>` | 有 n 处有内容的图没有识别。开了图片理解时解析阶段不出，由 figure 阶段按结果算（有内容的 − 已识别 − 装饰图）：超出上限、超时、被拒、失败、送 OCR 的页上的图都算 | F1 已有，F3 改 |
| `figures_unreadable:<n>` | 有 n 处图没取到（`unreadable` 各项之和）；F4 起含没有区域、渲染失败的 OCR 图 | F1 已有 |
| `figures_failed:<n>`、`figures_rejected:<码>` | 见第 5.3 节 | F3 已有 |
| `noise_high:<百分比>` | 清洗去掉的字符超过 30%（严格大于；`chars_removed / chars_in` 四舍五入取整）。chunk 阶段和 `cleaning` 一起写，按告警码替换：重新分块时旧的这一条先去掉，不超过 30% 就不再有 | K-Q2 已做 |

- 图片告警并进解析结果的 `warnings`（`parse_stage.with_figure_warnings`），解析计划、OCR 合并、OCR 退回本地都沿用它，不会丢。
- 管理后台：文档详情的解析报告里显示图片统计，告警码按 i18n 翻成短句（「3 处图片未识别」）。F5 起文档接口（`DocumentOut`，列表、详情等）带 `warnings`（取 `parse_report.warnings` 里的非空字符串），列表上有告警的行在状态后面显示告警图标，悬停列出告警。

### 8.3 样本库与回归

目标：改解析、清洗、分块规则时，离线看到对每类文档的影响，不靠上线后用户发现。

- **公开样本**：`backend/tests/corpus/knowledge/`，只放生成合成文档的代码和期望，不放真实文档：
  - 沿用 `tests/helpers/knowledge_parsing_samples.py` 的做法，用 Pillow、python-docx、python-pptx 现场生成：研报式 PDF（页眉页脚、水印网址、图表页、编号标题）、带截图的 Word、带图片的 PPT、PPT 导出的 PDF（16:9、母版页眉、送 OCR 的章节扉页、图表页）、带懒加载占位图的公众号 md；
  - OCR 和视觉模型的回包录下来存成 JSON，测试里回放，不联网。
- **期望**：每个样本一份 `expect.yaml`，写「必须出现」「不能出现」（如 `data:image`、水印网址）、段落数范围、标题路径。作为 unit 测试跑。
- **私有样本**：`backend/.local-corpus/`（加进 `.gitignore`），放用户自己的真实文档和录下的回包。脚本 `scripts/knowledge_corpus_report.py` 对每份文档输出段落数、检索块数、噪音占比、图片统计，并和上次的结果对比。真实文档不进仓库。
- 检索效果仍由评测集（knowledge-v1.md 第 8.5 节）的召回率兜底。

### 8.4 样本库暴露的解析问题与修正（K-Q2）

样本库（第 8.3 节）的 `known_issues` 记下了 8 个问题，K-Q2 修好后都改成了正面的期望。清洗、分段的规则写在 knowledge-v1.md 第 5 节，这里记解析和插回这两侧：

- **PDF 的编号标题**（`parsing/numbered_headings.py`）：文本层只有一行一行的字，没有标题信息，标题行和上下行成了一段，清洗时又被当成断行接起来（「…的领跑者一、公司概况示例医疗成立于…」），段落的标题路径都是空的。现在插件按编号认出标题行，单独成标题块：
  - 认的编号：「第一章」「第一篇」「第一部分」、「第一节」、「一、」、「（一）」、两到四级的「1.1」「1.1.1」；
  - 层级按文档里出现过的编号种类排，依次是 1、2、3 级：只有「一、」「1.1」的文档，「一、」是 1 级；另有「第一章」时，「一、」往下排一级。全部页读完再定层级；
  - 宁可漏认：一行超过 40 字、有句内标点（，。；！？）、以冒号结尾的不算；编号后面要有汉字或字母开头的标题文字（「第一章」「第一节」可以单独成行）；一级的阿拉伯数字编号（「1.」「2、」）和有序列表分不开，不认；「2.5 亿元」这类编号后紧跟单位的、目录行（带引导点或以页码结尾）、表格行（标题文字里有两个连着的数）不算。
  - 不带编号的标题（「风险提示」「免责声明」）认不出来，仍和下一行接成一句。要靠字号、字重，pypdfium2 能取每个字的字号，留到以后。
- **幻灯片式 PDF 的页标题**（`parsing/slides.py`，2026-12-22）：PPT 导出的 PDF、横版研报的页标题大多不带编号，整份认不出一个标题，正文按段落最大字数硬打包。真实的一份 35 页行业报告只分出 5 段，每段 840–960 token、标题路径都是空的，页标题还和下一行接成一句（「AI眼镜的潜在价值技术融合：…」）。幻灯片一页讲一件事，标题在最上面，所以整份是幻灯片时每页取一行作 1 级标题，分段就按页断开：
  - 认作幻灯片：有文字层的页不少于 2 页，其中横版页（宽不小于高的 1.2 倍，PDFium 的页面尺寸已按 /Rotate 转过）占八成以上，每页字数（不计空白）的中位数不超过 800。横放的文字稿、报表字多，不算；
  - 页标题取每页前 3 个非空行里的第一行，跳过母版的页眉页脚和没有汉字、字母的行（页码、日期、「01」）。页眉页脚的判断同清洗：至少 4 页的文档里，一半以上的页的前几行都有的文字，数字统一成 `#` 再比。跳过的行留在标题前面、顺序不变，清洗照常按每页的前两行把它们当页眉页脚删掉；
  - 宁可漏认：跳过之后的第一行超过 40 字、有逗号句号分号、以冒号结尾的，这一页不认标题，文字接在上一页的标题下面。问号、感叹号不算：「下一个增长点在哪里？」这样的页标题很常见；
  - 编号标题从 2 级排起（`heading_levels(..., top=2)`），挂在页标题下面；
  - 送 OCR 的页（封面、章节扉页常是图片字）：百度的标题层级是整份作业一起排的，封面标题 1 级，扉页、内容页的标题从 2 级起，扉页标题因此挂在上一页的页标题下面（「AI眼镜的发展现状与未来展望 / 中国AI眼镜行业概况介绍」）。插件在 `ParsedDocument.page_titles` 里记下是幻灯片，随 `local.json` 存下；合并 OCR 结果时（`ocr_merge.merge_pages`）每个 OCR 页的标题整体上提，最高的一个成 1 级，只有序号的「01」不算。不是幻灯片的文档不提：扫描页上的小节标题照旧挂在本地页的章标题下面；
  - 先逐页取文字、登记图片，最后排块：图片的位置按页回填到这一页最后一个块之后（`FigureNote.position`），和原来一样排在这一页的文字后面；
  - 页上的小标题（「定义：标志性技术革新节点」「2025 年出货规模」）没有标点，仍和下一行接成一句。要靠字号区分，样本 `slide_pdf` 记成 known_issue，和上一条一起留到以后。改了之后上面那份报告每页一段、各带页标题，6 个章节扉页的标题各自成段。
- **Word 的题注样式**（`plugins/docx.py`）：样式名 Caption、题注，或沿 basedOn 往上是它们的自定义样式，映射成 CAPTION。图片理解插回描述时并进「[图] 标题」那一行（「[图] 图 1 新建报销单页面」），不再单独成一行、同一句标题出现两次；紧挨在表格前的题注（表题）分段时和表格同一段。
- **先清洗原文、再插回图片描述**（`version_rows.prepare_blocks`）：原来 chunk 阶段先插回、再清洗。PDF 的图排在这一页文字之后，插回的描述成了这一页的「末两行」，页脚就删不掉了。现在页眉页脚、水印、样板文字只在原文里找；描述只做逐块规整。`content.md` 照旧按插回后、未清洗的块渲染，同解析阶段。
- **插回时比较图注和标题先做 NFKC**：图注在插回之前已经清洗过（全角标点成了半角），模型给的标题还没有，不统一就判断不出包含关系，标题行会写成「标题（图注）」两遍。
- **描述正文以表格开头时，标题行记成 CAPTION**（`figures/insert.py`）：按表题规则和表格同一段，不留在上一段正文的末尾；结论句短的话按短段规则并进这张表。图表描述（标题行、表格、结论句）因此是一整段。

第 9 条（正文里的全角标点被 NFKC 改成半角，管理后台显示的正文也是半角）是 knowledge-v1 定的规则，要等用户决定，K-Q2 没动。

## 9 配置（前缀 `KNOWLEDGE_`）

F2 加了 `FIGURE_DEFAULT_ROUTE`，F3 加了其余几项：F1 的上限从模块常量改成 `ParseLimits` 里的配置值。

| 名称 | 默认 | 状态 |
| --- | --- | --- |
| `FIGURE_DEFAULT_ROUTE` | 空 | F2 已加 |
| `FIGURE_MAX_PIXELS` | 40000000 | F3 已加 |
| `FIGURE_MAX_BYTES` | 10485760 | F3 已加 |
| `FIGURE_MAX_EXTRACT` | 500 | F3 已加：一份文档最多检查的不同图片数 |
| `FIGURE_TIMEOUT_SECONDS` | 1800 | F3 已加 |
| `FIGURE_CONCURRENCY` | 4 | F3 已加 |

## 10 代码归属与实施顺序

| 步骤 | 内容 | 验收 |
| --- | --- | --- |
| F1（已完成） | `ir.FigureNote`、`parsing/figures.py`（判断、登记、重复图、报告与告警）；md、html、docx、pptx、pdf 插件登记图片；解析报告的 `figures` 与两条告警；文档详情显示图片统计 | 各格式的图片位置、分类有单测；文本块与 F1 之前完全一致，只多统计和告警 |
| F2（已完成） | 迁移 0006：`figure` 阶段（只放开取值，`DocumentStage` 和任务在 F3 加）、知识库三列与 CHECK；设置接口与校验、`supports_vision`；`make gen-api`，新建表单带上默认值 | 安全测试覆盖新字段的权限；外发开关关着时拒绝开启 |
| F3（已完成） | 块结构 FIGURE 与 `blocks.json` v2；取图、缩放、存图；`figures/prompt.py`、`describe_figures` 任务、`figures.json`；chunk 阶段插回；OCR 之后有 FIGURE 块时进 figure 阶段；管理后台的阶段名、失败原因、识别统计与两条新告警 | 回放录制的模型回包，三类图片（截图、流程图、图表）的描述进入正确位置的检索块；单张失败不影响文档（`test_knowledge_figure_pipeline_pg.py`、`test_knowledge_figure_stage_pg.py`） |
| F4（已完成） | 百度适配器给图片区域换算 `region`；OCR 合并时裁图、存图、放 FIGURE 块（`ingest/ocr_figures.py`、`ingest/figures/crops.py`）；单张图片文件整图识别 | 实测坐标换算后，研报 PDF 的图表区域能裁准（第 11 节第 5 条）；`test_knowledge_ocr_figures_pg.py` |
| F5（已完成） | 管理后台：知识库设置里的图片理解（第 7 节）、文档列表的告警图标（`DocumentOut.warnings`）、解析报告里的 OCR 与识别花费、重新解析确认框的视觉模型费用提示 | 组件测试；中英文 i18n 键一致 |
| F6 | 样本库、`expect.yaml`、`knowledge_corpus_report.py` | 现有三项分块规则（短段合并、标题去重、水印）各有样本覆盖 |

F1 不调任何外部模型，可以先单独上线：先让「丢了多少图」看得见。

## 11 待定

1. **默认开关**（已定）：`figure_mode` 默认 `off`，按知识库手动打开，避免意外花费。
2. **默认模型**（已定，2026-12-21）：实测 `qwen-vl-max` 已下线，40 张图全部 404。百炼预设换成 `qwen4-max`、`qwen3.7-plus`、`qwen3.8-flash` 三款通用多模态模型，不再单列 VL 模型。仍不写死默认模型：`KNOWLEDGE_FIGURE_DEFAULT_ROUTE` 默认空，开图片理解时在库上选。
3. **远程图片**：公众号文章另存的 md 里，图片多是 `https://mmbiz.qpic.cn/…` 这样的远程地址。要拉取的话，走 `SafeHttpClient`（已有防 SSRF 和体积上限），再加域名白名单。（已定）v1 先不拉，计入 `linked`；提示用户「另存为 PDF」。
4. **百度 `analysis_chart`**：用真实统计图测一次 PaddleOCR-VL 的图表解析。效果够好的话，走 OCR 的 PDF 里的图表可以省掉视觉模型调用。
5. **OCR 坐标**（已定，2026-12-21 实测）：一份 4 页 A4 研报走 Unlimited-OCR，`meta` 是 595×842（PDF 磅），`position` 是左上角原点的 `[x, y, w, h]`。每页页眉 logo 的版面框 `[45, 20, 164, 33]` 和 PDF 里图片对象的实际位置（x=49、y=22、158×30）基本重合；按比例从 2 倍渲染页上裁出的第 1 页「股价走势图」区域正好是整张图，没有多切或少切。换算只依赖 `meta` 的宽高，和渲染倍数无关。
   - 同时看到：这张股价图是矢量路径画的，不是图片对象。有文字层的页走本地解析时看不到它，只有这页送 OCR（扫描页，或解析模式选 OCR）才会被裁出来。
   - 没验证的：`page_angle` 不为 0（百度自动纠偏的扫描页）时坐标是不是纠偏后的；CropBox 与 MediaBox 不一致的 PDF（PDFium 按 CropBox 渲染）。这次的样本 `page_angle` 都是 0。
