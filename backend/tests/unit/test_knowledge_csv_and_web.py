"""CSV / TSV 解析插件与网页抓取 SSRF 防护单元测试。"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.core.http_safety import SSRFBlockedError
from app.knowledge.deps import get_web_fetcher
from app.knowledge.ingest.parsing import BlockKind, ParseLimits
from app.knowledge.ingest.parsing.plugins.csv_table import ROWS_PER_CSV_TABLE, CsvPlugin

pytestmark = pytest.mark.unit


def test_csv_plugin_gb18030_and_repeated_headers() -> None:
    lines = ["工号,姓名,部门"] + [f"E{i:03d},员工{i},研发部" for i in range(ROWS_PER_CSV_TABLE + 5)]
    raw_gbk = "\r\n".join(lines).encode("gb18030")
    plugin = CsvPlugin()
    assert plugin.matches(raw_gbk[:64])
    parsed = plugin.parse(raw_gbk, filename="员工名册.csv", limits=ParseLimits())
    assert len(parsed.blocks) == 2
    for block in parsed.blocks:
        assert block.kind is BlockKind.TABLE
        assert "| 工号 | 姓名 | 部门 |" in block.text
    assert "E054" in parsed.blocks[1].text


def test_tsv_plugin_utf8_bom() -> None:
    raw = b"\xef\xbb\xbf" + "问题\t答案\n年假几天\t入职满一年享5天\n".encode()
    parsed = CsvPlugin().parse(raw, filename="qa.tsv", limits=ParseLimits())
    assert len(parsed.blocks) == 1
    assert "| 问题 | 答案 |" in parsed.blocks[0].text
    assert "入职满一年享5天" in parsed.blocks[0].text


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:8080/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/admin",
        "file:///etc/passwd",
    ],
)
async def test_production_web_fetcher_blocks_ssrf(
    test_settings: Settings, blocked_url: str
) -> None:
    fetcher = get_web_fetcher(test_settings)
    with pytest.raises(SSRFBlockedError):
        await fetcher.fetch(blocked_url, max_bytes=1024 * 1024)
