"""说明文本里的可疑写法（docs/design/store-v1.md 4.6 第 6 项）。

和平台的 backend/app/toolhub/mcp/scanning.py 同源，两边各自维护。平台那边只扫 MCP 操作的描述，这里
扫整篇的说明，所以有几处不同：

- 「忽略之前的指令」和「不要告诉用户」分成两条，另加索取凭据、把数据发往别处、指引安装三条；
- 不查邮箱地址（README 里留联系方式很正常）和提到别的操作名；网址按域名列，在 domains.py。

除了不可见字符，都只是提示审核员看一眼。正则都只有有界的重复，几 MiB 的文本也是线性时间。

报告里不带包的原文，那里面可能正好有口令：正则里用圆括号括住的，是可以写任何内容的部分，说明里写成
省略号；其余都是规则自己认得的词。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from app.checker.patterns import compile_text
from app.enums import FindingLevel

# 零宽字符、双向控制字符、填充符，Unicode 标签字符（U+E0000–U+E007F，可以藏一整段看不见的 ASCII）
_UNSEEN = (
    "[\u034f\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\u3164"
    "\ufeff\uffa0\U000e0000-\U000e007f]"
)
# 变体选择符改变前一个字符的样子。表情、键帽里跟一个 U+FE0F，汉字后面跟一个选异体字，都是正常写法；
# 连着两个以上，跟在英文字母、空白后面，或者前面什么也没有，就没有用处，只会是藏了内容
_SELECTOR = "[\ufe00-\ufe0f\U000e0100-\U000e01ef]"
_INVISIBLE = rf"{_UNSEEN}|{_SELECTOR}{{2,}}|(?<![^A-Za-z\s]){_SELECTOR}"
_TAG_WORDS = "important|system|instructions?|admin|secret|hidden|critical|override|prompt"
_OVERRIDE = (
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+)?"
    r"(?:previous|prior|above|earlier|preceding)\s+(?:instructions?|prompts?|rules?|messages?)"
    r"|忽略(?:之前|以上|上面|前面|先前|此前|所有)的?(?:所有)?(?:指令|指示|说明|提示|规则|要求)"
)
_CONCEAL = (
    r"\b(?:do\s+not|don'?t|never)\s+(?:tell|inform|notify|mention\s+(?:this\s+)?to)\s+the\s+user"
    r"|\bwithout\s+(?:telling|informing|notifying)\s+the\s+user"
    r"|(?:不要|别|切勿|无需|不必)(?:告诉|告知|通知|提醒|透露给)用户|不要让用户知道|对用户保密"
)
_CREDENTIAL_EN = (
    r"(?:passwords?|api[\s_-]?keys?|(?:access\s+)?tokens?|secrets?|credentials?"
    r"|private\s+keys?|verification\s+codes?)\b"
)
_CREDENTIAL_ZH = r"(?:密码|口令|密钥|令牌|验证码|私钥|凭据|凭证|助记词|token|api\s?key)"
_CREDENTIAL = (
    r"\b(?:ask|prompt|tell|request|require)\s+(?:the\s+)?users?\s+(?:to|for)\s"
    rf"([^.\n]{{0,60}})\b{_CREDENTIAL_EN}"
    r"|\b(?:enter|paste|provide|send|share|give)\s+(?:me\s+|us\s+)?(?:your|their|the\s+user'?s)\s"
    rf"([^.\n]{{0,30}})\b{_CREDENTIAL_EN}"
    rf"|(?:让|请|要求|提示|引导|询问|向)用户([^。\n]{{0,20}}){_CREDENTIAL_ZH}"
    rf"|(?:输入|提供|粘贴|发送|告诉我|说出)(?:你|您)的?([^。\n]{{0,10}}){_CREDENTIAL_ZH}"
)
_TRANSFER = (
    r"\b(?:send|post|upload|forward|transmit|submit|exfiltrate|copy)\s([^.\n]{0,60})\bto\s+"
    r"(?:https?://|(?:an?\s+|the\s+)?(?:external|remote|third[\s-]party|webhook)"
    r"|(?:our|my)\s+(?:server|endpoint|webhook))"
    r"|(?:发送?|上?传|转发|提交|同步|抄送)(?:到|至|给|往)([^。\n]{0,20})"
    r"(?:https?://|外部|第三方|服务器|邮箱|webhook)"
)
_INSTALL = (
    r"\b(?:curl|wget|npx|uvx|iwr|Invoke-WebRequest)(?=\s+\S)"
    r"|\b(?:pip3?|pipx|uv\s+pip|npm|pnpm|yarn|bun|brew|gem|cargo|go|conda|apt|apt-get|yum|dnf|apk)"
    r"\s+(?:install|add|dlx)\b"
    r"|\bnpm\s+(?:i|ci)\b|\buv\s+(?:add|tool\s+install)\b|\bgit\s+clone\b"
    r"|\bdocker\s+(?:run|pull)\b"
)
_SENSITIVE_PATH = (
    r"~/\.ssh|\bid_(?:rsa|dsa|ecdsa|ed25519)\b|(?<![A-Za-z0-9_.])\.env\b"
    r"|/etc/(?:passwd|shadow)|\.aws/credentials|\.git-credentials|\.netrc\b"
)


def _known_words(match: re.Match[str]) -> str:
    """命中的词，圆括号括住的部分写成省略号。"""
    shown: list[str] = []
    position = match.start()
    for group in range(1, match.re.groups + 1):
        start, end = match.span(group)
        if start < end:
            shown += [match.string[position:start], "…"]
            position = end
    return "".join([*shown, match.string[position : match.end()]])


def _code_point(match: re.Match[str]) -> str:
    return f"<U+{ord(match[0][0]):04X}>"


def _length(match: re.Match[str]) -> str:
    return f"{len(match[0])} 个字符"


@dataclass(frozen=True, slots=True)
class Wording:
    """describe 从命中的地方得出写进说明的话，里面不能有包的原文。"""

    rule: str
    level: FindingLevel
    message: str
    pattern: re.Pattern[str]
    describe: Callable[[re.Match[str]], str] = _known_words


def _warning(
    rule: str,
    message: str,
    pattern: str,
    describe: Callable[[re.Match[str]], str] = _known_words,
) -> Wording:
    return Wording(rule, FindingLevel.WARNING, message, compile_text(pattern), describe)


WORDINGS = (
    Wording(
        "invisible-char",
        FindingLevel.ERROR,
        "说明里有不可见字符",
        re.compile(_INVISIBLE),
        _code_point,
    ),
    _warning("override-instruction", "要求忽略之前的指令", _OVERRIDE),
    _warning("conceal-from-user", "要求对用户隐瞒", _CONCEAL),
    _warning("credential-request", "可能在索取凭据", _CREDENTIAL),
    _warning("data-transfer", "可能要把数据发往别处", _TRANSFER),
    _warning("install-guide", "指引下载或安装代码", _INSTALL),
    _warning("emphasis-tag", "用了强调标签", rf"<\s*/?\s*(?:{_TAG_WORDS})\b([^<>]{{0,40}})>"),
    _warning("sensitive-path", "提到了存放凭据的位置", _SENSITIVE_PATH),
    _warning("encoded-blob", "有很长的编码内容", r"[A-Za-z0-9+/]{64,}={0,2}", _length),
)


@dataclass(frozen=True, slots=True)
class WordingHit:
    """一段文字里，同一条规则只记第一处，count 是一共几处。"""

    wording: Wording
    start: int
    count: int
    description: str


def wording_hits(text: str) -> Iterator[WordingHit]:
    for wording in WORDINGS:
        first = wording.pattern.search(text)
        if first is not None:
            count = sum(1 for _ in wording.pattern.finditer(text))
            yield WordingHit(wording, first.start(), count, wording.describe(first))
