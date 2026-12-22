"""HTTP 请求节点的渲染：占位符替换出的值按位置编码。

见 agent-v1.md 第 3.3 节，toolhub-v1.md 8.6、15.2 第 6 条。模板用 parse_template 切分
（和发布校验认的是同一套占位符），值用 ctx.resolve 取，转文本的规则同 engine/render.py 的
render_value：字符串原样，null 为空串，其余转紧凑 JSON。只替换、不截断：超长由 toolhub 按上限拒绝，
悄悄截断会改掉请求。

- 地址：协议、主机、端口必须写死（发布时查过，这里再防一次），第一个占位符之前要有完整的
  scheme://host[:port]，后面紧跟 / 或 ?。路径里的值按路径段百分号编码（/ 也编码），值不能单独
  凑成 . 或 .. 段：编码挡不住点段，它会跳出搭建者写的路径；查询串里的按
  application/x-www-form-urlencoded；片段里的同路径（toolhub 不收带片段的地址）。
- query：名值对原样交给 toolhub，由它编码后追加到地址后面（HttpCall.query）。
- 请求头：值里有 CR、LF、NUL 时失败（toolhub 也会拒，这里先拦）。
- 请求体：json 里引号内的占位符做 JSON 字符串转义（不带外层引号），裸占位符换成 JSON 值，
  渲染完要能解析成 JSON；form 按 application/x-www-form-urlencoded；text 原样。
不满足的，节点失败 HTTP_FAILED；值里有无法用 UTF-8 编码的字符（落单的代理字符）也一样。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any
from urllib.parse import quote, quote_plus, urlencode

from app.agent.dsl import HttpAuthCredential, HttpBody, HttpPair, HttpRequestConfig, Ref
from app.agent.dsl.template import RefSegment, TextSegment
from app.runtime.engine.context import NodeExecutionError
from app.runtime.engine.pool import encode_json
from app.runtime.engine.render import Segment, render_value, template_segments
from app.runtime.enums import RunErrorCode
from app.toolhub.service import HttpCall

__all__ = [
    "Resolve",
    "http_call",
    "render_body",
    "render_headers",
    "render_json",
    "render_plain",
    "render_url",
]

# 取引用的值：ctx.resolve
Resolve = Callable[[Ref], Any]

# scheme://authority：authority 里不能有 / ? # 和空白；端口、用户信息合不合规由 toolhub 校验
_ORIGIN = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^/?#\s]+")
_AUTHORITY_END = ("/", "?")
_SCHEME_SEPARATOR = "://"
_PATH_END = re.compile(r"[?#]")
_HEADER_FORBIDDEN = re.compile(r"[\r\n\x00]")
_DOT_SEGMENTS = frozenset({".", ".."})
# 查点段时代替占位符的值：它自己凑不成点段
_MASK = "x"


class _UrlPart(Enum):
    PATH = auto()
    QUERY = auto()
    FRAGMENT = auto()


def _failed(message: str) -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.HTTP_FAILED, message)


def _value(segment: RefSegment, resolve: Resolve) -> Any:
    return resolve(Ref(ref=(segment.namespace, segment.name)))


def render_plain(template: str, resolve: Resolve) -> str:
    """原样替换，规则同 ctx.render，不截断：query、请求头、表单和 text 请求体用。

    query 和请求头原样交给 toolhub，先试一次 UTF-8 编码：值里有落单的代理字符时
    抛 UnicodeEncodeError，由 http_call 记成 HTTP_FAILED，不留给 toolhub。
    """
    text = "".join(
        segment.text if isinstance(segment, TextSegment) else render_value(_value(segment, resolve))
        for segment in template_segments(template)
    )
    text.encode("utf-8")
    return text


# ---------------------------------------------------------------- 地址


def _check_origin(segments: Sequence[Segment]) -> None:
    first = segments[0] if segments else None
    prefix = first.text if isinstance(first, TextSegment) else ""
    match = _ORIGIN.match(prefix)
    if match is None:
        raise _failed("地址要以写死的协议和主机开头")
    templated = any(isinstance(segment, RefSegment) for segment in segments)
    if templated and not prefix.startswith(_AUTHORITY_END, match.end()):
        raise _failed("地址的协议、主机和端口里不能有占位符")


def _advance(part: _UrlPart, text: str) -> _UrlPart:
    """一段文字之后到了地址的哪一部分：遇到 ? 进查询串，遇到 # 进片段。"""
    if part is _UrlPart.FRAGMENT or "#" in text:
        return _UrlPart.FRAGMENT
    if part is _UrlPart.QUERY or "?" in text:
        return _UrlPart.QUERY
    return _UrlPart.PATH


def _encode(text: str, part: _UrlPart) -> str:
    if part is _UrlPart.QUERY:
        return quote_plus(text)
    return quote(text, safe="")


def _path_segments(url: str) -> list[str]:
    """协议和主机之后、? 或 # 之前的路径，按 / 切开。"""
    after = url.split(_SCHEME_SEPARATOR, 1)[1]
    return _PATH_END.split(after, maxsplit=1)[0].split("/")[1:]


def _reject_dot_segments(url: str, masked: str) -> None:
    """值里的 / ? # 都编码了，两边切出来的段一一对应；只怪占位符凑出来的点段，搭建者写的不管。"""
    pairs = zip(_path_segments(url), _path_segments(masked), strict=True)
    if any(got in _DOT_SEGMENTS and written not in _DOT_SEGMENTS for got, written in pairs):
        raise _failed("地址路径里的占位符不能替换成 . 或 ..")


def render_url(template: str, resolve: Resolve) -> str:
    segments = template_segments(template)
    _check_origin(segments)
    rendered: list[str] = []
    masked: list[str] = []
    part = _UrlPart.PATH
    for segment in segments:
        if isinstance(segment, TextSegment):
            rendered.append(segment.text)
            masked.append(segment.text)
            part = _advance(part, segment.text)
        else:
            rendered.append(_encode(render_value(_value(segment, resolve)), part))
            masked.append(_MASK)
    url = "".join(rendered)
    _reject_dot_segments(url, "".join(masked))
    return url


# ---------------------------------------------------------------- 请求头与请求体


def render_headers(pairs: Sequence[HttpPair], resolve: Resolve) -> tuple[tuple[str, str], ...]:
    headers = tuple((pair.name, render_plain(pair.value, resolve)) for pair in pairs)
    for name, value in headers:
        if _HEADER_FORBIDDEN.search(value):
            raise _failed(f"请求头 {name} 的值里有换行或空字符")
    return headers


@dataclass
class _JsonScan:
    """只看搭建者写的文字段，记下此刻在不在 JSON 字符串里：替换进去的值不改变这个状态。"""

    in_string: bool = False
    escaped: bool = False

    def feed(self, text: str) -> None:
        for char in text:
            if self.escaped:
                self.escaped = False
            elif self.in_string and char == "\\":
                self.escaped = True
            elif char == '"':
                self.in_string = not self.in_string


def _json_piece(value: Any, scan: _JsonScan) -> str:
    if not scan.in_string:
        return encode_json(value)
    if scan.escaped:
        # 反斜杠会吃掉转义结果的第一个字符，值就能跳出字符串
        raise _failed("JSON 请求体里，占位符前面不能紧跟反斜杠")
    return json.dumps(render_value(value), ensure_ascii=False)[1:-1]


def _no_constant(name: str) -> Any:
    raise ValueError(f"JSON 里不能有 {name}")


def render_json(template: str, resolve: Resolve) -> str:
    scan = _JsonScan()
    pieces: list[str] = []
    for segment in template_segments(template):
        if isinstance(segment, TextSegment):
            scan.feed(segment.text)
            pieces.append(segment.text)
        else:
            pieces.append(_json_piece(_value(segment, resolve), scan))
    text = "".join(pieces)
    try:
        json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError) as exc:
        raise _failed("JSON 请求体渲染后不是合法的 JSON") from exc
    return text


def render_body(body: HttpBody, resolve: Resolve) -> bytes | None:
    if body.kind == "json":
        return render_json(body.content, resolve).encode("utf-8")
    if body.kind == "form":
        pairs = [(pair.name, render_plain(pair.value, resolve)) for pair in body.form]
        return urlencode(pairs).encode("ascii")
    if body.kind == "text":
        return render_plain(body.content, resolve).encode("utf-8")
    return None


def _render_call(config: HttpRequestConfig, resolve: Resolve) -> HttpCall:
    auth = config.auth
    credential = auth.credential_id if isinstance(auth, HttpAuthCredential) else None
    return HttpCall(
        method=config.method,
        url=render_url(config.url, resolve),
        query=tuple((pair.name, render_plain(pair.value, resolve)) for pair in config.query),
        headers=render_headers(config.headers, resolve),
        body=render_body(config.body, resolve),
        body_kind=config.body.kind,
        credential_id=credential or None,
        timeout_ms=config.timeout_ms,
    )


def http_call(config: HttpRequestConfig, resolve: Resolve) -> HttpCall:
    """按配置渲染出要交给 toolhub 的请求；不满足上面的规则时抛 NodeExecutionError(HTTP_FAILED)。"""
    try:
        return _render_call(config, resolve)
    except UnicodeEncodeError as exc:
        raise _failed("请求里有无法用 UTF-8 编码的字符") from exc
