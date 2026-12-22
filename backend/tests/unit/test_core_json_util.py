"""json_util 换成标准库后，输出要和原先的 orjson（OPT_UTC_Z）逐字节一致。

期望值是换掉之前用 orjson 3.13.0 实际跑出来的结果。ETag 和幂等键按这些字节算哈希，变了就会失效。
"""

from __future__ import annotations

import dataclasses
import enum
import json
import math
from datetime import UTC, date, datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from app.core.utils.json_util import dumps_bytes, dumps_str, loads


class _Kind(enum.StrEnum):
    A = "a"


class _Level(enum.IntEnum):
    B = 2


class _Plain(enum.Enum):
    C = "c"


@dataclasses.dataclass
class _Row:
    x: int
    when: datetime
    tags: tuple[str, ...] = ()
    score: float = 0.5


@dataclasses.dataclass(slots=True, frozen=True)
class _Ref:
    kind: _Kind
    id: UUID


_ID = UUID("0193f0c4-1234-7abc-8def-0123456789ab")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(2026, 12, 22, 5, 6, 7, 951212, tzinfo=UTC), '"2026-12-22T05:06:07.951212Z"'),
        (datetime(2026, 12, 22, 5, 6, 7, tzinfo=UTC), '"2026-12-22T05:06:07Z"'),
        (datetime(2026, 12, 22, 5, 6, 7, 123000, tzinfo=UTC), '"2026-12-22T05:06:07.123000Z"'),
        (datetime(2026, 12, 22, 5, 6, 7, tzinfo=ZoneInfo("UTC")), '"2026-12-22T05:06:07Z"'),
        (
            datetime(2026, 12, 22, 13, 6, 7, tzinfo=ZoneInfo("Asia/Shanghai")),
            '"2026-12-22T13:06:07+08:00"',
        ),
        (
            datetime(2026, 12, 22, 1, 6, 7, tzinfo=timezone(timedelta(hours=-5, minutes=-30))),
            '"2026-12-22T01:06:07-05:30"',
        ),
        (datetime(2026, 12, 22, 5, 6, 7, 5), '"2026-12-22T05:06:07.000005"'),
        (date(2026, 12, 22), '"2026-12-22"'),
        (time(1, 2, 3, 40), '"01:02:03.000040"'),
        (_ID, '"0193f0c4-1234-7abc-8def-0123456789ab"'),
        ([_Kind.A, _Level.B, _Plain.C, {"k": _Kind.A}], '["a",2,"c",{"k":"a"}]'),
        (
            _Row(1, datetime(2026, 1, 1, tzinfo=UTC), ("t",)),
            '{"x":1,"when":"2026-01-01T00:00:00Z","tags":["t"],"score":0.5}',
        ),
        (_Ref(_Kind.A, UUID(int=7)), '{"kind":"a","id":"00000000-0000-0000-0000-000000000007"}'),
        ({"a": [1, 2.5, None, True, False], "空": {}}, '{"a":[1,2.5,null,true,false],"空":{}}'),
        (
            [0.1, 1.0, 1e16, 1e22, -0.0, 123456789.125, 1e300],
            "[0.1,1.0,1e+16,1e+22,-0.0,123456789.125,1e+300]",
        ),
        ([0, -1, 2**63 - 1, -(2**63)], "[0,-1,9223372036854775807,-9223372036854775808]"),
        (
            '中文"\\/\n\t\r\b\f\x01\x1f\x7f\u2028é😀',
            '"中文\\"\\\\/\\n\\t\\r\\b\\f\\u0001\\u001f\x7f\u2028é😀"',
        ),
        ([[], {}, "", None], '[[],{},"",null]'),
    ],
)
def test_dumps_matches_orjson_output(value: object, expected: str) -> None:
    assert dumps_str(value) == expected
    assert dumps_bytes(value) == expected.encode("utf-8")


@pytest.mark.unit
def test_dumps_sort_keys_matches_orjson_order() -> None:
    value = {"b": 1, "a": {"d": 1, "c": [{"z": 1, "y": 2}]}, "中": 1, "Z": 0, "é": 2, "😀": 3}
    assert dumps_str(value, sort_keys=True) == (
        '{"Z":0,"a":{"c":[{"y":2,"z":1}],"d":1},"b":1,"é":2,"中":1,"😀":3}'
    )


@pytest.mark.unit
def test_dumps_writes_non_finite_floats_as_null() -> None:
    row = _Row(1, datetime(2026, 1, 1, tzinfo=UTC), (), math.inf)
    value = [math.nan, math.inf, -math.inf, {"x": math.nan}, row]
    assert dumps_str(value) == (
        '[null,null,null,{"x":null},{"x":1,"when":"2026-01-01T00:00:00Z","tags":[],"score":null}]'
    )
    assert dumps_str(math.nan) == "null"


@pytest.mark.unit
def test_dumps_small_floats_use_python_repr() -> None:
    # 和 orjson 唯一的差别：orjson 写 0.000025、1e-7，标准库写 2.5e-05、1e-07，解析回来的值相同
    assert dumps_str([2.5e-5, 1e-7]) == "[2.5e-05,1e-07]"
    assert loads(dumps_str([2.5e-5, 1e-7])) == [2.5e-5, 1e-7]


@pytest.mark.unit
@pytest.mark.parametrize("value", [{1, 2}, b"x", object()])
def test_dumps_rejects_unsupported_types(value: object) -> None:
    with pytest.raises(TypeError, match="not JSON serializable"):
        dumps_str(value)


@pytest.mark.unit
@pytest.mark.parametrize(
    "data", [b'{"m":"\xe4\xb8\xad"}', bytearray(b'{"m":"\xe4\xb8\xad"}'), '{"m":"中"}']
)
def test_loads_accepts_bytes_bytearray_and_str(data: bytes | bytearray | str) -> None:
    assert loads(data) == {"m": "中"}


@pytest.mark.unit
def test_loads_accepts_memoryview() -> None:
    assert loads(memoryview(b"[1,2]")) == [1, 2]


@pytest.mark.unit
@pytest.mark.parametrize("data", [b"NaN", b"[Infinity]", b"[-Infinity]", b"\xff", b'{"a":'])
def test_loads_rejects_non_standard_json_with_decode_error(data: bytes) -> None:
    with pytest.raises(json.JSONDecodeError):
        loads(data)
