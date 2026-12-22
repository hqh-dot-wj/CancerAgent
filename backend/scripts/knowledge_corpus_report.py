"""样本文档的本地解析与分块统计（docs/design/knowledge-figures-v1.md 第 8.3 节）。

对 backend/.local-corpus/ 下每份文档跑一遍本地流水线：解析 → 插 FIGURE 块 → 合并 OCR →
清洗 → 插回图片描述 → 分段 → 分块（后三步和分块阶段共用 version_rows.prepare_blocks、
build_paragraphs），输出段落数、检索块数、噪音占比、图片统计，并和上次的结果对比。
上次的结果存在 .local-corpus/.corpus-report.json（加 --no-save 不覆盖）。

不调任何外部模型，OCR 和视觉模型的结果只从文档旁边录好的回包回放：
- <文件名>.ocr.json：百度文档解析的结果 JSON（按页序覆盖送 OCR 的全部页），或流水线存下的
  ocr/{n}.json（几个作业就写成数组）；
- <文件名>.figures.json：流水线存下的 figures.json，或 {"replies": {图片 sha256: 模型输出原文}}。
没有回包时，要 OCR 的页按跳过算，图片按未识别算。tests/corpus/knowledge 的样本也走这里。

用法（仓库根目录）：uv run --directory backend python scripts/knowledge_corpus_report.py
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 直接运行脚本时找得到 app

from app.knowledge.enums import ParseMode
from app.knowledge.file_types import extension_of
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks, build_paragraphs
from app.knowledge.ingest.cleaning import CleaningStats, noise_warning
from app.knowledge.ingest.figure_store import wanted_figures
from app.knowledge.ingest.figures.outcome import EMPTY_OUTPUT
from app.knowledge.ingest.figures.prompt import parse_output
from app.knowledge.ingest.figures.state import (
    DescriptionKind,
    FigureItem,
    FigureStatus,
    load_figures,
)
from app.knowledge.ingest.ocr_merge import job_output, load_job_output, merge_pages
from app.knowledge.ingest.parsing import (
    Block,
    BlockKind,
    ParsedDocument,
    ParseError,
    ParseLimits,
    decide,
    is_image,
    resolve_plugin,
)
from app.knowledge.ingest.parsing.figures import (
    NOT_DESCRIBED_WARNING,
    UNREADABLE_WARNING,
    figure_report,
    insert_figure_blocks,
)
from app.knowledge.ingest.parsing.limits import DEFAULT_FIGURE_MAX_INSPECTED
from app.knowledge.ingest.version_rows import prepare_blocks
from app.knowledge.schemas.common import ChunkPolicy
from app.model_hub.adapters.baidu_doc_layout import normalize_baidu_result
from scripts.text_table import markdown_table

__all__ = [
    "CORPUS_DIR",
    "REPORT_NAME",
    "CorpusResult",
    "Replay",
    "analyze",
    "corpus_files",
    "described_item",
    "figure_items",
    "format_report",
    "main",
]

CORPUS_DIR = Path(__file__).resolve().parents[1] / ".local-corpus"
REPORT_NAME = ".corpus-report.json"
REPORT_VERSION = 1
OCR_SUFFIX = ".ocr.json"
FIGURES_SUFFIX = ".figures.json"
REPLAY_INVALID = "REPLAY_INVALID"  # 回包读不懂
_REPLAY_SUFFIXES = (OCR_SUFFIX, FIGURES_SUFFIX)
_PDF = ".pdf"
_PERCENT = 100
_NOISE_DIGITS = 1
# 有内容的图全留下：回包里有哪张就描述哪张，上限同一份文档最多检查的张数
_LIMITS = ParseLimits(figure_keep=DEFAULT_FIGURE_MAX_INSPECTED)
_FIGURE_COLUMNS = ("found", "content", "described", "filtered", "unreadable")
_HEADERS = ("文档", "段落", "检索块", "噪音", "图片 找到·有内容·已识别·过滤·没取到", "告警")

type Summary = dict[str, Any]


class _Refused(Exception):
    """解析计划不让解析，如要 OCR 却没有回包；code 是文档错误码。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Replay:
    """录下的回包：ocr 的格式见模块说明，figures 的键是图片原始字节的 sha256。"""

    ocr: Any = None
    figures: Mapping[str, FigureItem] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CorpusResult:
    """一份文档的结果。error 不为空时没跑完（错误码），其余各项为空。"""

    name: str
    paragraphs: tuple[ParagraphDraft, ...] = ()
    chunks: tuple[str, ...] = ()
    cleaning: CleaningStats = field(default_factory=CleaningStats)
    figures: Mapping[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    error: str | None = None

    def summary(self) -> Summary:
        """存进 .corpus-report.json、下次拿来比对的部分。"""
        return {
            "paragraphs": len(self.paragraphs),
            "chunks": len(self.chunks),
            "noise_pct": round(self.cleaning.noise_ratio * _PERCENT, _NOISE_DIGITS),
            "cleaning": self.cleaning.dump(),
            "figures": dict(self.figures),
            "warnings": list(self.warnings),
            "error": self.error,
        }


# ---------------------------------------------------------------- 回包


def described_item(text: str) -> FigureItem:
    """模型对一张图的输出原文 → figures.json 的条目，判断同 figure 阶段：输出为空记失败。"""
    parsed = parse_output(text)
    if parsed.kind is DescriptionKind.DECORATIVE:
        return FigureItem(FigureStatus.DECORATIVE, kind=parsed.kind, title=parsed.title)
    if not (parsed.title or parsed.content):
        return FigureItem(FigureStatus.FAILED, error=EMPTY_OUTPUT)
    return FigureItem(
        FigureStatus.DESCRIBED, kind=parsed.kind, title=parsed.title, content=parsed.content
    )


def figure_items(payload: Mapping[str, Any]) -> dict[str, FigureItem]:
    """figures.json，或 {"replies": {sha256: 模型输出原文}}。读不懂时抛 ValueError。"""
    if "items" in payload:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return dict(load_figures(raw).items)
    replies = payload.get("replies") or {}
    return {str(key): described_item(str(text)) for key, text in replies.items()}


def _ocr_blocks(payload: Any, pages: Sequence[int]) -> list[Block]:
    """百度原始结果按 pages 换回原文页码；ocr/{n}.json 里的页码本来就是原文页码。"""
    jobs = payload if isinstance(payload, list) else [payload]
    blocks: list[Block] = []
    for job in jobs:
        if isinstance(job, Mapping) and "blocks" in job:
            raw = json.dumps(job, ensure_ascii=False).encode("utf-8")
            blocks.extend(load_job_output(raw).blocks)
        else:
            layout, _ = normalize_baidu_result(job)
            blocks.extend(job_output(pages, layout).blocks)
    return blocks


# ---------------------------------------------------------------- 流水线


def _figure_stats(
    parsed: ParsedDocument, figure_blocks: Iterable[Block], replay: Replay
) -> dict[str, int]:
    """parse_report.figures 的几项，按「处」计数；described、decorative 数 FIGURE 块的结果。

    filtered、unreadable 是合计，各原因（small、placeholder、linked 等）的处数也平铺在里面。
    """
    report = figure_report(parsed.figures or ())
    found = (replay.figures.get(block.figure or "") for block in figure_blocks)
    statuses = Counter(item.status for item in found if item is not None)
    return {
        "found": report["found"],
        "content": report["content"],
        "filtered": sum(report["filtered"].values()),
        "unreadable": sum(report["unreadable"].values()),
        "described": statuses[FigureStatus.DESCRIBED],
        "decorative": statuses[FigureStatus.DECORATIVE],
        **report["filtered"],
        **report["unreadable"],
    }


def _warnings(
    base: Iterable[str], figures: Mapping[str, int], cleaning: CleaningStats
) -> tuple[str, ...]:
    codes = list(base)
    missing = figures["content"] - figures["described"] - figures["decorative"]
    if missing > 0:
        codes.append(f"{NOT_DESCRIBED_WARNING}:{missing}")
    if figures["unreadable"]:
        codes.append(f"{UNREADABLE_WARNING}:{figures['unreadable']}")
    noise = noise_warning(cleaning)
    if noise is not None:
        codes.append(noise)
    return tuple(codes)


def _planned_blocks(
    filename: str, parsed: ParsedDocument, replay: Replay
) -> tuple[ParsedDocument, tuple[str, ...]]:
    """按 auto 模式出解析计划（有 OCR 回包才算有 OCR 可用），插 FIGURE 块、合并 OCR。

    送 OCR 的页上的图不插，同解析阶段。返回（合并后的文档，计划的告警）：文档的 ocr_pages 是
    送了 OCR 的页，同 blocks.json。计划不让解析时抛 _Refused。
    """
    decision = decide(
        mode=ParseMode.AUTO,
        parsed=parsed,
        ocr_available=replay.ocr is not None,
        is_image=is_image(filename),
        is_pdf=extension_of(filename) == _PDF,
    )
    if decision.error_code is not None:
        raise _Refused(decision.error_code.value)
    blocks = parsed.blocks
    if not decision.whole_file:
        images = replay.figures.keys() & parsed.figure_images.keys()
        wanted = wanted_figures(parsed.figures or (), images, decision.ocr_pages)
        blocks = insert_figure_blocks(blocks, parsed.figures or (), wanted)
    local = ParsedDocument(blocks, parsed.page_count)
    if decision.needs_ocr:
        pages = decision.ocr_pages or tuple(range(1, (parsed.page_count or 1) + 1))
        local = ParsedDocument(blocks, parsed.page_count, pages, page_titles=parsed.page_titles)
        local = merge_pages(local, _ocr_blocks(replay.ocr, pages))
    return local, decision.warnings


def analyze(
    filename: str, data: bytes, replay: Replay | None = None, *, policy: ChunkPolicy | None = None
) -> CorpusResult:
    """跑一份文档。解析失败（含要 OCR 却没有回包）时 error 是错误码；回包读不懂抛 ValueError。"""
    replay = replay or Replay()
    policy = policy or ChunkPolicy.model_validate({})
    try:
        parsed = resolve_plugin(filename, data).parse(data, filename=filename, limits=_LIMITS)
        planned, base_warnings = _planned_blocks(filename, parsed, replay)
    except ParseError as exc:
        return CorpusResult(filename, error=exc.code.value)
    except _Refused as exc:
        return CorpusResult(filename, error=exc.code)
    figure_blocks = [block for block in planned.blocks if block.kind is BlockKind.FIGURE]
    figures = _figure_stats(parsed, figure_blocks, replay)
    cleaned, cleaning = prepare_blocks(planned.blocks, replay.figures)
    paragraphs = tuple(build_paragraphs(cleaned, policy, ocr_pages=planned.ocr_pages))
    chunks = tuple(chunk for draft in paragraphs for chunk in build_chunks(draft, policy))
    warnings = _warnings(base_warnings, figures, cleaning)
    return CorpusResult(filename, paragraphs, chunks, cleaning, figures, warnings)


# ---------------------------------------------------------------- 报告


def corpus_files(root: Path) -> list[Path]:
    """root 下的文档（含子目录）：不含回包、点开头的文件（上次的报告）；按路径排序。"""
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and not path.name.startswith(".")
        and not path.name.endswith(_REPLAY_SUFFIXES)
    )


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _load_replay(document: Path) -> Replay:
    ocr = _read_json(document.with_name(document.name + OCR_SUFFIX))
    figures = _read_json(document.with_name(document.name + FIGURES_SUFFIX))
    return Replay(ocr, figure_items(figures) if isinstance(figures, Mapping) else {})


def _analyze_file(path: Path) -> Summary:
    try:
        return analyze(path.name, path.read_bytes(), _load_replay(path)).summary()
    except ValueError:
        return CorpusResult(path.name, error=REPLAY_INVALID).summary()


def _delta(now: float, before: object) -> str:
    """和上次比的变化，如「（+2）」；上次没有这一项或没变时为空。"""
    if not isinstance(before, int | float) or isinstance(before, bool) or before == now:
        return ""
    return f"（{now - before:+g}）"


def _figures_cell(now: Mapping[str, int], before: object) -> str:
    cell = "·".join(str(now.get(key, 0)) for key in _FIGURE_COLUMNS)
    changed = isinstance(before, Mapping) and any(
        before.get(key, 0) != now.get(key, 0) for key in _FIGURE_COLUMNS
    )
    if not changed or not isinstance(before, Mapping):
        return cell
    return f"{cell}（上次 {'·'.join(str(before.get(key, 0)) for key in _FIGURE_COLUMNS)}）"


def _warnings_cell(now: Sequence[str], before: object) -> str:
    cell = "、".join(now)
    if not isinstance(before, list):
        return cell
    added = [code for code in now if code not in before]
    gone = [code for code in before if code not in now]
    notes = [f"新增 {'、'.join(added)}"] * bool(added) + [f"消失 {'、'.join(gone)}"] * bool(gone)
    return f"{cell}（{'；'.join(notes)}）" if notes else cell


def _row(name: str, now: Summary, before: Summary | None) -> list[str]:
    old = before or {}
    if now["error"]:
        return [name, "", "", "", "", now["error"]]
    return [
        name if before is not None else f"{name}（新增）",
        f"{now['paragraphs']}{_delta(now['paragraphs'], old.get('paragraphs'))}",
        f"{now['chunks']}{_delta(now['chunks'], old.get('chunks'))}",
        f"{now['noise_pct']}%{_delta(now['noise_pct'], old.get('noise_pct'))}",
        _figures_cell(now["figures"], old.get("figures")),
        _warnings_cell(now["warnings"], old.get("warnings")),
    ]


def format_report(current: Mapping[str, Summary], previous: Mapping[str, Summary]) -> str:
    """每份文档一行，括号里是和上次比的变化；上次有、这次没有的文档列在表后。"""
    rows = [_row(name, summary, previous.get(name)) for name, summary in current.items()]
    lines = [f"共 {len(current)} 份文档", "", markdown_table(_HEADERS, rows)]
    gone = sorted(name for name in previous if name not in current)
    if gone:
        lines += ["", f"上次有、这次没有：{'、'.join(gone)}"]
    return "\n".join(lines)


def _previous(path: Path) -> dict[str, Summary]:
    try:
        payload = _read_json(path)
    except ValueError:
        return {}
    documents = payload.get("documents") if isinstance(payload, Mapping) else None
    return dict(documents) if isinstance(documents, Mapping) else {}


def _save(path: Path, current: Mapping[str, Summary]) -> None:
    payload = {"version": REPORT_VERSION, "documents": dict(current)}
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="样本文档的本地解析与分块统计，和上次的结果对比")
    parser.add_argument("--dir", type=Path, default=CORPUS_DIR, help="样本目录")
    parser.add_argument("--no-save", action="store_true", help="不覆盖上次的结果")
    args = parser.parse_args(argv)
    root: Path = args.dir
    if not root.is_dir():
        print(f"没有样本目录：{root}", file=sys.stderr)
        return 1
    report_path = root / REPORT_NAME
    files = corpus_files(root)
    current = {path.relative_to(root).as_posix(): _analyze_file(path) for path in files}
    print(format_report(current, _previous(report_path)))
    if not args.no_save:
        _save(report_path, current)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
