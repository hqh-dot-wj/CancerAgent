"""手工修改的继承（knowledge-admin-v2.md 第 4 节）：纯函数 plan_manual_edits、mark_origins。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from app.knowledge.enums import ParagraphOrigin
from app.knowledge.ingest.chunking import ParagraphDraft
from app.knowledge.ingest.manual_edits import (
    NO_MANUAL_EDITS,
    AddedParagraph,
    EditedParagraph,
    ManualEdits,
    PlannedParagraph,
    mark_origins,
    plan_manual_edits,
)
from app.knowledge.text import paragraph_sha

pytestmark = pytest.mark.unit

TITLE = ("手册",)


def drafts(*contents: str) -> list[ParagraphDraft]:
    return [ParagraphDraft(title_path=TITLE, content=text, page_start=1) for text in contents]


def contents(paragraphs: Sequence[PlannedParagraph]) -> list[str]:
    return [item.draft.content for item in paragraphs]


def test_no_manual_edits_keeps_drafts_as_parsed() -> None:
    plan = plan_manual_edits(drafts("甲", "乙"), NO_MANUAL_EDITS)
    assert [item.draft.content for item in plan.paragraphs] == ["甲", "乙"]
    assert {item.origin for item in plan.paragraphs} == {ParagraphOrigin.PARSED}
    assert plan.report() == {"kept_edited": 0, "kept_added": 0, "kept_removed": 0, "overridden": 0}
    assert plan.warning() is None
    assert plan.removed == ()


def test_unchanged_source_keeps_edit_removal_and_appends_added() -> None:
    manual = ManualEdits(
        edited=(EditedParagraph(paragraph_sha("乙"), ("手册", "改过"), "乙（手改）"),),
        added=(AddedParagraph(("补充",), "手工补的一段"), AddedParagraph((), "又补一段")),
        removed=(paragraph_sha("丙"),),
    )
    plan = plan_manual_edits(drafts("甲", "乙", "丙", "丁"), manual)
    assert [item.draft.content for item in plan.paragraphs] == [
        "甲",
        "乙（手改）",
        "丁",
        "手工补的一段",
        "又补一段",
    ]
    origins = [(item.origin, item.origin_sha) for item in plan.paragraphs]
    assert origins == [
        (ParagraphOrigin.PARSED, None),
        (ParagraphOrigin.EDITED, paragraph_sha("乙")),
        (ParagraphOrigin.PARSED, None),
        (ParagraphOrigin.ADDED, None),
        (ParagraphOrigin.ADDED, None),
    ]
    edited = plan.paragraphs[1].draft
    assert (edited.title_path, edited.page_start) == (("手册", "改过"), 1)
    assert plan.removed == (paragraph_sha("丙"),)
    assert plan.report() == {"kept_edited": 1, "kept_added": 2, "kept_removed": 1, "overridden": 0}
    assert plan.warning() is None


def test_changed_source_overrides_edits_and_restores_removed() -> None:
    manual = ManualEdits(
        edited=(EditedParagraph(paragraph_sha("乙"), TITLE, "乙（手改）"),),
        added=(AddedParagraph(TITLE, "手工补的一段"),),
        removed=(paragraph_sha("丙"),),
    )
    plan = plan_manual_edits(drafts("甲", "乙（源文件新版）", "丙（源文件新版）"), manual)
    assert [item.draft.content for item in plan.paragraphs] == [
        "甲",
        "乙（源文件新版）",
        "丙（源文件新版）",
        "手工补的一段",
    ]
    assert plan.removed == ()
    assert plan.report() == {"kept_edited": 0, "kept_added": 1, "kept_removed": 0, "overridden": 2}
    assert plan.warning() == "manual_overridden:2"


def test_duplicate_source_paragraphs_consume_one_record_each() -> None:
    """源文件里有两段一样的：一条删除记录只删一份，一条手改只换一份。"""
    sha = paragraph_sha("重复")
    removed_once = plan_manual_edits(drafts("重复", "重复"), ManualEdits(removed=(sha,)))
    assert contents(removed_once.paragraphs) == ["重复"]
    assert removed_once.removed == (sha,)
    edited_once = plan_manual_edits(
        drafts("重复", "重复"), ManualEdits(edited=(EditedParagraph(sha, TITLE, "改了第一份"),))
    )
    assert contents(edited_once.paragraphs) == ["改了第一份", "重复"]
    assert [item.origin for item in edited_once.paragraphs] == [
        ParagraphOrigin.EDITED,
        ParagraphOrigin.PARSED,
    ]


def test_removal_wins_over_edit_for_the_same_hash() -> None:
    sha = paragraph_sha("乙")
    manual = ManualEdits(edited=(EditedParagraph(sha, TITLE, "乙（手改）"),), removed=(sha,))
    plan = plan_manual_edits(drafts("乙"), manual)
    assert plan.paragraphs == ()
    assert (plan.kept_removed, plan.overridden) == (1, 1)


def test_mark_origins_writes_row_columns_in_order() -> None:
    manual = ManualEdits(
        edited=(EditedParagraph(paragraph_sha("甲"), TITLE, "甲（手改）"),),
        added=(AddedParagraph(TITLE, "补"),),
    )
    plan = plan_manual_edits(drafts("甲", "乙"), manual)
    rows: list[dict[str, object]] = [{"position": n} for n in range(len(plan.paragraphs))]
    mark_origins(rows, plan)
    assert [(row["origin"], row["origin_sha"]) for row in rows] == [
        ("edited", paragraph_sha("甲")),
        ("parsed", None),
        ("added", None),
    ]
    with pytest.raises(ValueError):
        mark_origins(rows[:1], plan)
