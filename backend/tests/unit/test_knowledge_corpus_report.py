"""scripts/knowledge_corpus_report.py：回包的两种格式、缺回包时的处理、和上次结果的对比。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.knowledge.ingest.figures.state import (
    DescriptionKind,
    FigureItem,
    FiguresFile,
    FigureStatus,
    dump_figures,
)
from app.knowledge.ingest.ocr_merge import dump_job_output, job_output
from app.model_hub.adapters.baidu_doc_layout import normalize_baidu_result
from scripts.knowledge_corpus_report import (
    REPORT_NAME,
    Replay,
    analyze,
    corpus_files,
    described_item,
    figure_items,
    format_report,
    main,
)
from tests.corpus.knowledge.samples import research_report, wechat_article

pytestmark = pytest.mark.unit

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "knowledge"
SCANNED_PAGE = 4  # 研报样本里的扫描页


def _baidu_result() -> dict[str, object]:
    return json.loads((CORPUS / "research_report" / "ocr.json").read_text(encoding="utf-8"))


def _wechat_files(root: Path) -> Path:
    sample = wechat_article()
    path = root / "articles" / sample.filename
    path.parent.mkdir(parents=True)
    path.write_bytes(sample.data)
    digest = hashlib.sha256(sample.images["app_home"]).hexdigest()
    reply = '{"kind": "text", "title": "费用报销首页", "content": "新建报销"}'
    replay = {"replies": {digest: reply}}
    figures = path.with_name(path.name + ".figures.json")
    figures.write_text(json.dumps(replay, ensure_ascii=False), encoding="utf-8")
    return path


def test_described_item_follows_figure_stage_rules() -> None:
    assert described_item('{"kind": "chart", "title": "营收", "content": "| a |"}') == FigureItem(
        FigureStatus.DESCRIBED, kind=DescriptionKind.CHART, title="营收", content="| a |"
    )
    decorative = described_item('{"kind": "decorative", "title": "背景", "content": "x"}')
    assert decorative.status is FigureStatus.DECORATIVE
    assert decorative.content == ""
    assert described_item("   ").status is FigureStatus.FAILED
    assert described_item("不是 JSON 的输出").kind is DescriptionKind.UNKNOWN


def test_figures_json_and_replies_give_the_same_items() -> None:
    item = FigureItem(FigureStatus.DESCRIBED, kind=DescriptionKind.TEXT, title="首页", content="a")
    stored = dump_figures(FiguresFile(source="sha", started_at=1.0, items={"d1": item}))
    reply = '{"kind": "text", "title": "首页", "content": "a"}'
    assert figure_items(json.loads(stored)) == figure_items({"replies": {"d1": reply}})


def test_stored_ocr_output_replays_like_the_baidu_result() -> None:
    """流水线存下的 ocr/{n}.json（页码已是原文页码）和百度原始结果跑出一样的段落。"""
    sample = research_report()
    layout, _ = normalize_baidu_result(_baidu_result())
    stored = dump_job_output(job_output([SCANNED_PAGE], layout), [SCANNED_PAGE], {})
    from_baidu = analyze(sample.filename, sample.data, Replay(_baidu_result()))
    from_stored = analyze(sample.filename, sample.data, Replay([json.loads(stored)]))
    assert from_stored.paragraphs == from_baidu.paragraphs
    assert any(p.title_path[:1] == ("三、盈利预测与估值",) for p in from_stored.paragraphs)


def test_missing_ocr_replay_skips_scanned_pages() -> None:
    sample = research_report()
    result = analyze(sample.filename, sample.data)
    assert result.error is None
    assert f"ocr_skipped_pages:{SCANNED_PAGE}" in result.warnings
    assert "figures_not_described:1" in result.warnings  # 没有视觉模型回包
    assert not any("盈利预测" in p.content for p in result.paragraphs)


def test_image_without_ocr_replay_is_an_error() -> None:
    sample = wechat_article()
    result = analyze("截图.png", sample.images["app_home"])
    assert result.error == "OCR_UNAVAILABLE"
    assert result.summary()["paragraphs"] == 0


def test_corpus_files_skip_replays_and_dotfiles(tmp_path: Path) -> None:
    document = _wechat_files(tmp_path)
    (tmp_path / REPORT_NAME).write_text("{}", encoding="utf-8")
    (tmp_path / "a.pdf.ocr.json").write_text("{}", encoding="utf-8")
    assert corpus_files(tmp_path) == [document]


def test_main_saves_and_compares_with_last_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _wechat_files(tmp_path)
    assert main(["--dir", str(tmp_path)]) == 0
    first = capsys.readouterr().out
    assert "articles/新版费用系统上线.md（新增）" in first
    saved = json.loads((tmp_path / REPORT_NAME).read_text(encoding="utf-8"))
    summary = saved["documents"]["articles/新版费用系统上线.md"]
    assert summary["paragraphs"] == 3
    assert summary["figures"]["described"] == 1
    assert summary["warnings"] == ["figures_unreadable:3"]

    text = (
        document.read_text(encoding="utf-8")
        + "\n## 四、联系我们\n\n财务部分机 8001，工作日 9:00—18:00。\n"
    )
    document.write_text(text, encoding="utf-8")
    assert main(["--dir", str(tmp_path), "--no-save"]) == 0
    second = capsys.readouterr().out
    assert "4（+1）" in second  # 多了一节，多一个段落
    assert "（新增）" not in second
    resaved = json.loads((tmp_path / REPORT_NAME).read_text(encoding="utf-8"))
    assert resaved == saved  # --no-save 不覆盖上次的结果


def test_unreadable_replay_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    document = _wechat_files(tmp_path)
    document.with_name(document.name + ".figures.json").write_text("{", encoding="utf-8")
    assert main(["--dir", str(tmp_path), "--no-save"]) == 0
    assert "REPLAY_INVALID" in capsys.readouterr().out


def test_missing_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--dir", str(tmp_path / "nope")]) == 1
    assert "没有样本目录" in capsys.readouterr().err


def test_format_report_marks_changes_and_removed_documents() -> None:
    before = {
        "a.pdf": {
            "paragraphs": 10,
            "chunks": 12,
            "noise_pct": 12.5,
            "figures": {"found": 3, "content": 1, "described": 1, "filtered": 2, "unreadable": 0},
            "warnings": ["figures_unreadable:1"],
            "error": None,
        },
        "gone.docx": {"paragraphs": 1, "error": None},
    }
    now = {
        "a.pdf": {
            "paragraphs": 8,
            "chunks": 12,
            "noise_pct": 31.0,
            "figures": {"found": 3, "content": 1, "described": 0, "filtered": 2, "unreadable": 0},
            "warnings": ["noise_high:31"],
            "error": None,
        },
        "b.png": {"error": "OCR_UNAVAILABLE"},
    }
    report = format_report(now, before)
    row = next(line for line in report.splitlines() if line.startswith("| a.pdf"))
    assert "8（-2）" in row
    assert "| 12 " in row
    assert "31.0%（+18.5）" in row
    assert "3·1·0·2·0（上次 3·1·1·2·0）" in row
    assert "新增 noise_high:31" in row
    assert "消失 figures_unreadable:1" in row
    assert "OCR_UNAVAILABLE" in report
    assert report.splitlines()[0] == "共 2 份文档"
    assert report.splitlines()[-1] == "上次有、这次没有：gone.docx"
