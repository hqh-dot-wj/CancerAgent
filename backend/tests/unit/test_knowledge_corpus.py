"""样本库回归（knowledge-figures-v1.md 第 8.3 节）：每个样本满足自己目录里的 expect.yaml。

样本在 tests/corpus/knowledge，字段说明见那里的 __init__.py。期望里的文字按 NFKC 规整后再比，
和清洗一致：写全角标点也能对上。整个模块禁止联网，OCR 和视觉模型只回放录好的回包。
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import socket
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.knowledge.ingest.chunking import ParagraphDraft, ParagraphKind
from app.knowledge.ingest.parsing.numbered_headings import numbered_kind
from scripts.knowledge_corpus_report import CorpusResult, Replay, analyze, figure_items
from tests.corpus.knowledge.samples import SAMPLES

pytestmark = pytest.mark.unit

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "knowledge"
SAMPLE_NAMES = sorted(SAMPLES)
# 必须各有样本覆盖的分块规则（knowledge-admin-v2.md 第 6 节）
REQUIRED_COVERS = frozenset({"short_merge", "title_dedup", "watermark"})

type Evidence = Callable[[str, CorpusResult, Mapping[str, Any]], bool]


def _figure(key: str) -> Evidence:
    return lambda _, result, __: result.figures.get(key, 0) > 0


def _warned(prefix: str, result: CorpusResult) -> bool:
    return any(code.startswith(prefix) for code in result.warnings)


def _numbered_heading(_: str, result: CorpusResult, __: Mapping[str, Any]) -> bool:
    titles = (title for paragraph in result.paragraphs for title in paragraph.title_path)
    return any(numbered_kind(title) is not None for title in titles)


def _slide_titles(_: str, result: CorpusResult, __: Mapping[str, Any]) -> bool:
    """PDF 里不带编号的页标题成了标题路径（文本层本来没有标题信息），至少两页。"""
    if not result.name.casefold().endswith(".pdf"):
        return False
    titled = (p for p in result.paragraphs if len(p.title_path) == 1)
    pages = {p.page_start for p in titled if numbered_kind(p.title_path[0]) is None}
    return len(pages) >= 2


def _table_neighbours(_: str, result: CorpusResult, __: Mapping[str, Any]) -> bool:
    """有表格段带着不是表格行的说明行（表题、引导语、注释）。"""
    tables = (p for p in result.paragraphs if p.kind is ParagraphKind.TABLE)
    return any("|" not in line for table in tables for line in table.content.split("\n"))


def _heading_only(_: str, result: CorpusResult, __: Mapping[str, Any]) -> bool:
    return any(p.title_path and p.content == p.title_path[-1] for p in result.paragraphs)


FIGURE_CAPTION_HEAD = re.compile(r"\[图(?:表)?\] [图表] ?\d")


def _figure_caption(_: str, result: CorpusResult, __: Mapping[str, Any]) -> bool:
    """图注并进了描述的标题行：「[图] 图 1 …」。"""
    return any(FIGURE_CAPTION_HEAD.search(p.content) for p in result.paragraphs)


# covers 里每一项在结果或期望里要有对应的证据，免得写了覆盖、实际没覆盖
EVIDENCE: dict[str, Evidence] = {
    "page_edges": lambda _, result, __: result.cleaning.page_edges > 0,
    "watermark": lambda _, result, __: result.cleaning.watermarks > 0,
    "boilerplate": lambda _, result, __: result.cleaning.boilerplate > 0,
    "numbered_heading": _numbered_heading,
    "slide_title": _slide_titles,
    "table_neighbours": _table_neighbours,
    "heading_only": _heading_only,
    "figure_caption": _figure_caption,
    "short_merge": lambda _, __, expect: bool(expect.get("same_paragraph")),
    "title_dedup": lambda _, __, expect: bool(expect.get("title_paths")),
    "ordinal_heading": lambda _, __, expect: bool(expect.get("title_paths")),
    "ocr_replay": lambda name, result, _: (
        (CORPUS / name / "ocr.json").is_file() and not _warned("ocr_skipped_pages:", result)
    ),
    "figure_description": _figure("described"),
    "decorative_figure": _figure("decorative"),
    "small_figure": _figure("small"),
    "thin_figure": _figure("thin"),
    "blank_figure": _figure("blank"),
    "repeated_figure": _figure("repeated"),
    "lazy_placeholder": _figure("placeholder"),
    "linked_figure": _figure("linked"),
    "not_described": lambda _, result, __: _warned("figures_not_described:", result),
}


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def deny(*_: object, **__: object) -> None:
        raise AssertionError("样本库不许联网")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    yield


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


@functools.cache
def _expect(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((CORPUS / name / "expect.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{name}/expect.yaml 不是映射"
    return loaded


def _replay(name: str, images: Mapping[str, bytes]) -> Replay:
    """vision.json 按图片名记回包，换成图片原始字节的 sha256。"""
    vision = _read_json(CORPUS / name / "vision.json") or {"replies": {}}
    replies: dict[str, str] = vision["replies"]
    unknown = sorted(set(replies) - set(images))
    assert not unknown, f"{name}/vision.json 里的图片名在样本里找不到: {unknown}"
    by_digest = {hashlib.sha256(images[key]).hexdigest(): text for key, text in replies.items()}
    return Replay(_read_json(CORPUS / name / "ocr.json"), figure_items({"replies": by_digest}))


@functools.cache
def _result(name: str) -> CorpusResult:
    sample = SAMPLES[name]()
    return analyze(sample.filename, sample.data, _replay(name, sample.images))


def _haystack(result: CorpusResult) -> str:
    titles = (" / ".join(paragraph.title_path) for paragraph in result.paragraphs)
    contents = (paragraph.content for paragraph in result.paragraphs)
    return "\n".join([*contents, *titles])


def _matches(paragraph: ParagraphDraft, entry: Mapping[str, Any]) -> bool:
    """entry 里有 path 时标题路径要正好相同；contains 是正文包含，equals 是正文相同。"""
    if "path" in entry and paragraph.title_path != tuple(_nfkc(t) for t in entry["path"]):
        return False
    if "equals" in entry:
        return paragraph.content == _nfkc(entry["equals"])
    return _nfkc(entry["contains"]) in paragraph.content


def _describe(result: CorpusResult) -> str:
    return "\n".join(f"{list(p.title_path)}: {p.content[:80]!r}" for p in result.paragraphs)


def _check_range(actual: int, bounds: Mapping[str, int] | None, label: str) -> None:
    if bounds is None:
        return
    low, high = bounds.get("min", 0), bounds.get("max", actual)
    assert low <= actual <= high, f"{label} {actual} 不在 {low}–{high} 之间"


# ---------------------------------------------------------------- 样本库本身


def test_sample_dirs_match_builders() -> None:
    dirs = {path.parent.name for path in CORPUS.glob("*/expect.yaml")}
    assert dirs == set(SAMPLES)


def test_required_rules_are_covered() -> None:
    covered = {cover for name in SAMPLE_NAMES for cover in _expect(name).get("covers", ())}
    assert covered >= REQUIRED_COVERS


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_covers_have_evidence(name: str) -> None:
    result, expect = _result(name), _expect(name)
    for cover in expect.get("covers", ()):
        assert cover in EVIDENCE, f"不认识的 covers: {cover}"
        assert EVIDENCE[cover](name, result, expect), f"写了覆盖 {cover}，结果里看不出来"


# ---------------------------------------------------------------- 逐个样本


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_sample_parses(name: str) -> None:
    result = _result(name)
    assert result.error is None
    assert result.chunks


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_counts(name: str) -> None:
    result, expect = _result(name), _expect(name)
    _check_range(len(result.paragraphs), expect.get("paragraphs"), "段落数")
    _check_range(len(result.chunks), expect.get("chunks"), "检索块数")


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_cleaning_and_figures(name: str) -> None:
    result, expect = _result(name), _expect(name)
    cleaning = result.cleaning.dump()
    for key, value in (expect.get("cleaning") or {}).items():
        assert cleaning[key] == value, f"cleaning.{key}: {cleaning[key]} ≠ {value}"
    for key, value in (expect.get("figures") or {}).items():
        actual = result.figures.get(key, 0)
        assert actual == value, f"figures.{key}: {actual} ≠ {value}（{dict(result.figures)}）"


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_warnings(name: str) -> None:
    expect = _expect(name)
    if "warnings" in expect:
        assert sorted(_result(name).warnings) == sorted(expect["warnings"])


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_must_and_must_not_contain(name: str) -> None:
    result, expect = _result(name), _expect(name)
    haystack = _haystack(result)
    missing = [text for text in expect.get("must_contain", ()) if _nfkc(text) not in haystack]
    present = [text for text in expect.get("must_not_contain", ()) if _nfkc(text) in haystack]
    assert not missing, f"没有出现: {missing}\n{_describe(result)}"
    assert not present, f"不该出现: {present}\n{_describe(result)}"


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_same_paragraph(name: str) -> None:
    result = _result(name)
    for group in _expect(name).get("same_paragraph", ()):
        texts = [_nfkc(text) for text in group]
        assert any(
            all(text in paragraph.content for text in texts) for paragraph in result.paragraphs
        ), f"没有一个段落同时含有 {group}\n{_describe(result)}"


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_title_paths(name: str) -> None:
    result = _result(name)
    for entry in _expect(name).get("title_paths", ()):
        assert any(_matches(paragraph, entry) for paragraph in result.paragraphs), (
            f"找不到段落 {entry}\n{_describe(result)}"
        )


@pytest.mark.parametrize("name", SAMPLE_NAMES)
def test_known_issues_still_present(name: str) -> None:
    """问题修好了，这里就会失败：把这一条从 known_issues 改成正面的期望。"""
    result = _result(name)
    for entry in _expect(name).get("known_issues", ()):
        assert any(_matches(paragraph, entry) for paragraph in result.paragraphs), (
            f"已知问题看不到了，改成正面的期望：{entry['note']}\n{_describe(result)}"
        )
