"""知识库解析、清洗、分块的样本库（docs/design/knowledge-figures-v1.md 第 8.3 节）。

samples.py 现场生成合成文档；每个样本一个目录，目录名和 samples.SAMPLES 的键一致：
- expect.yaml：期望，tests/unit/test_knowledge_corpus.py 逐项检查；
- ocr.json：百度文档解析的结果 JSON（合成的，只覆盖送 OCR 的页，按页序）；
- vision.json：视觉模型对每张图的输出原文 {"replies": {图片名: 文本}}，图片名见 samples.py。
样本走 scripts/knowledge_corpus_report.py 的 analyze：本地解析、回放回包、清洗、分段、分块，不联网。

expect.yaml 的字段（都可以省略）：
- covers：覆盖的规则和问题，取值见测试里的 EVIDENCE（每一项都要在结果里看得出来）；
- paragraphs、chunks：段落数、检索块数的范围 {min, max}；
- cleaning：清洗统计里要核对的项（精确值），如 page_edges、watermarks、boilerplate；
- figures：图片统计里要核对的项（精确值）：found、content、filtered、unreadable、described、
  decorative，以及各过滤、没取到的原因（small、placeholder、linked 等）；
- warnings：告警的集合（精确）；
- must_contain、must_not_contain：段落正文和标题路径里必须出现、不能出现的文字；
- same_paragraph：每组文字要出现在同一个段落里（短段已经并进相邻段）；
- title_paths：{path, contains 或 equals}，要有一个段落的标题路径正好是 path，正文含 contains
  （或正好是 equals）；期望里的文字按 NFKC 规整后再比；
- known_issues：现有解析、分块的问题，{note, path?, contains 或 equals}。问题还在时测试通过；
  修好了测试会失败，提示把这一条改成正面的期望。
"""
