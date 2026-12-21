"""百度文档解析作业测试辅助：回放数据、按路径应答的假上游、装配好的模型中心。

调不到真实接口，请求与响应按百度智能云官方文档构造：
- 换令牌：https://ai.baidu.com/ai-doc/REFERENCE/Ck3dwjhhu
- PaddleOCR-VL（paddle-vl-parser）：https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk
- Unlimited-OCR（unlimited-ocr-parser）：https://cloud.baidu.com/doc/OCR/s/fmr1p39gb
- 通用错误码：https://ai.baidu.com/ai-doc/OCR/zkibizyhz
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx

from app.core.crypto import EnvelopeCipher
from app.model_hub.adapters import OAuth2TokenCache
from app.model_hub.doc_jobs import DocumentParseJobRunner, JobRunnerDeps
from app.model_hub.domain import ModelCategory
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.schemas import ModelCreateIn, PricingConfigIn, ProviderCreateIn
from app.model_hub.service import ModelHubService
from tests.helpers.http_recorder import RecordedExchange
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

BASE = "https://aip.baidubce.com"
PADDLE = "paddle-vl-parser"
UNLIMITED = "unlimited-ocr-parser"
API_KEY = "baidu-test-api-key-7f3a9c"
SECRET_KEY = "baidu-test-secret-key-41d8e2"
CREDENTIAL_JSON = json.dumps({"api_key": API_KEY, "secret_key": SECRET_KEY})
# 官方令牌形如 24.<hex>.2592000.<到期时间>.<用户号>-<应用号>
TOKEN = "24.6c5e1ff107f0e8bcef8c46d3424a0e78.2592000.1769904000.282335-118000001"
TOKEN_2 = "24.0d9a7be1c2f34a5b8e6d7c8b9a0f1e2d.2592000.1769904600.282335-118000001"
TASK_ID = "task-7d0a7b1e2c3f4a5b"
RESULT_SIGNATURE = "bce-auth-v1-7e2fsignedresultsig"
RESULT_URL = (
    f"https://bj.bcebos.com/v1/aip-doc-parse/result/7d0a7b1e.json?authorization={RESULT_SIGNATURE}"
)
PAGE_PRICE_CNY = 0.05
PDF_BYTES = b"%PDF-1.7\n%test-document\n" + bytes(range(64))
# PADDLE_RESULT 第 2 页那张图：在 595×842 的页上，按比例正好是 (0.2, 0.5, 0.8, 0.75)
IMAGE_POSITION = [119, 421, 357, 210.5]
IMAGE_REGION = (0.2, 0.5, 0.8, 0.75)
SECRETS = (TOKEN, TOKEN_2, API_KEY, SECRET_KEY, RESULT_SIGNATURE)


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def new_cipher() -> EnvelopeCipher:
    return EnvelopeCipher(active_version=1, key_ring={1: "doc-jobs-test-master-key-32bytes"})


def token_url(api_key: str = API_KEY, secret_key: str = SECRET_KEY) -> str:
    return (
        f"{BASE}/oauth/2.0/token?grant_type=client_credentials"
        f"&client_id={api_key}&client_secret={secret_key}"
    )


def task_url(model: str, token: str = TOKEN, *, query: bool = False) -> str:
    suffix = "/query" if query else ""
    return f"{BASE}/rest/2.0/brain/online/v2/{model}/task{suffix}?access_token={token}"


def token_body(token: str = TOKEN) -> dict[str, Any]:
    return {
        "refresh_token": "25.refresh-not-used",
        "expires_in": 2592000,
        "session_key": "9mzdDZXu-session",
        "access_token": token,
        "scope": "public brain_all_scope brain_doc_parse",
        "session_secret": "session-secret-not-used",
    }


def submit_body(task_id: str = TASK_ID) -> dict[str, Any]:
    return {"log_id": 1946215672081032531, "result": {"task_id": task_id}}


def error_body(code: int, message: str = "error") -> dict[str, Any]:
    return {"log_id": 1946215672081032532, "error_code": code, "error_msg": message}


def query_body(status: str, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"task_id": TASK_ID, "status": status, "task_error": None}
    result.update(extra)
    return {"log_id": 1946215672081032533, "result": result}


def success_query_body(pages: int = 2, url: str = RESULT_URL) -> dict[str, Any]:
    return query_body(
        "success",
        markdown_url="https://bj.bcebos.com/v1/aip-doc-parse/result/7d0a7b1e.md",
        parse_result_url=url,
        cost_page_num=pages,
    )


# PaddleOCR-VL 结果：pages[].layouts[]，表格 Markdown 在 pages[].tables[]，page_num 从 0 开始
PADDLE_RESULT: dict[str, Any] = {
    "file_name": "季度报告.pdf",
    "file_id": "file-7d0a7b1e",
    "pages": [
        {
            "page_id": "page-0",
            "page_num": 0,
            "page_angle": 0,
            "text": "2026 年第三季度经营报告 ...",
            "layouts": [
                {"layout_id": "p0-layout-0", "type": "header", "text": "内部资料"},
                {
                    "layout_id": "p0-layout-1",
                    "type": "doc_title",
                    "text": "2026 年第三季度经营报告",
                },
                {
                    "layout_id": "p0-layout-2",
                    "type": "paragraph_title",
                    "sub_type": "title_3",
                    "text": "一、营收概况",
                },
                {"layout_id": "p0-layout-3", "type": "text", "text": "本季度营收稳步增长。"},
                {"layout_id": "p0-layout-4", "type": "table", "text": ""},
                {"layout_id": "p0-layout-5", "type": "table_caption", "text": "表 1 营收构成"},
                {"layout_id": "p0-layout-6", "type": "number", "text": "1"},
            ],
            "tables": [
                {
                    "layout_id": "p0-layout-4",
                    "markdown": "| 项目 | 金额 |\n| --- | --- |\n| 营收 | 12.5 亿 |",
                    "table_html": "<table><tr><td>项目</td><td>金额</td></tr></table>",
                }
            ],
            "images": [],
        },
        {
            "page_id": "page-1",
            "page_num": 1,
            # 页面宽高（官方示例是 595×842）；layouts[].position 是 [x, y, w, h]，左上角加宽高
            "meta": {"page_width": 595, "page_height": 842},
            "layouts": [
                {"layout_id": "p1-layout-0", "type": "paragraph_title", "text": "二、成本"},
                {"layout_id": "p1-layout-1", "type": "display_formula", "text": "C = F + V"},
                {"layout_id": "p1-layout-2", "type": "algorithm", "text": "for i in rows: sum"},
                {
                    "layout_id": "p1-layout-3",
                    "type": "image",
                    "text": "",
                    "position": IMAGE_POSITION,
                },
                {"layout_id": "p1-layout-4", "type": "figure_title", "text": "图 1 成本趋势"},
                {"layout_id": "p1-layout-5", "type": "seal", "text": "财务专用章"},
                {"layout_id": "p1-layout-6", "type": "footnote", "text": "注：未经审计"},
            ],
            "tables": [],
        },
    ],
}

# Unlimited-OCR 结果：标题类型是 title，层级写在 sub_type（title_1、title_2）
UNLIMITED_RESULT: dict[str, Any] = {
    "file_name": "合同.pdf",
    "pages": [
        {
            "page_num": 0,
            "markdown": "# 采购合同 ...",
            "layouts": [
                {
                    "layout_id": "u0-layout-0",
                    "type": "title",
                    "sub_type": "title_1",
                    "text": "采购合同",
                },
                {
                    "layout_id": "u0-layout-1",
                    "type": "title",
                    "sub_type": "title_2",
                    "text": "第一条",
                },
                {"layout_id": "u0-layout-2", "type": "ref_text", "text": "见附件一"},
                {"layout_id": "u0-layout-3", "type": "equation", "text": "P = Q × U"},
                {"layout_id": "u0-layout-4", "type": "image_caption", "text": "附图"},
                {"layout_id": "u0-layout-5", "type": "page_footnote", "text": "第 1 页"},
                {"layout_id": "u0-layout-6", "type": "unknown_kind", "text": "其他"},
            ],
            "tables": [],
        }
    ],
}


def exchange(method: str, url: str, body: dict[str, Any] | bytes) -> RecordedExchange:
    content = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
    return RecordedExchange(
        method=method,
        url=url,
        status_code=200,
        headers={"content-type": "application/json"},
        body=content,
    )


def form_of(request: httpx.Request) -> dict[str, str]:
    parsed = parse_qs(request.content.decode("ascii"), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


Responder = Callable[[httpx.Request], httpx.Response]


@dataclass
class ScriptedBaidu:
    """按（模型，接口）排队应答的假百度上游；令牌接口与结果下载有默认应答。"""

    queues: dict[tuple[str, str], list[Responder]] = field(default_factory=dict)
    result_body: bytes = json.dumps(PADDLE_RESULT, ensure_ascii=False).encode()
    tokens: list[str] = field(default_factory=lambda: [TOKEN])
    requests: list[httpx.Request] = field(default_factory=list)

    def queue(self, model: str, endpoint: str, *responders: Responder) -> None:
        self.queues.setdefault((model, endpoint), []).extend(responders)

    def calls(self, endpoint: str, model: str | None = None) -> list[httpx.Request]:
        matched = [r for r in self.requests if _endpoint_of(r)[1] == endpoint]
        return [r for r in matched if model is None or _endpoint_of(r)[0] == model]

    def _token(self) -> httpx.Response:
        token = self.tokens.pop(0) if len(self.tokens) > 1 else self.tokens[0]
        return httpx.Response(200, json=token_body(token))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        model, endpoint = _endpoint_of(request)
        if endpoint == "token":
            return self._token()
        if endpoint == "result":
            return httpx.Response(200, content=self.result_body)
        pending = self.queues.get((model or "", endpoint))
        if not pending:
            raise AssertionError(f"未安排的请求: {endpoint} {model}")
        return pending.pop(0)(request)


def _endpoint_of(request: httpx.Request) -> tuple[str | None, str]:
    path = request.url.path
    if path == "/oauth/2.0/token":
        return None, "token"
    if request.url.host.endswith("bcebos.com"):
        return None, "result"
    parts = path.split("/")
    model = parts[6] if len(parts) > 6 else None
    return model, "query" if path.endswith("/query") else "submit"


def reply(body: dict[str, Any], status: int = 200) -> Responder:
    return lambda _request: httpx.Response(status, json=body)


@dataclass
class BaiduEnv:
    svc: ModelHubService
    store: InMemoryModelHubStore
    runner: DocumentParseJobRunner
    oauth_cache: OAuth2TokenCache
    provider_ids: list[str]
    model_ids: dict[str, str]


async def build_baidu_env(
    transport: httpx.AsyncBaseTransport,
    *,
    models: tuple[str, ...] = (PADDLE,),
    separate_providers: bool = False,
    api_options: dict[str, Any] | None = None,
    oauth_cache: OAuth2TokenCache | None = None,
    key_pool: CredentialPoolManager | None = None,
) -> BaiduEnv:
    """按 baidu-aip 预设建供应商与模型；separate_providers 时每个模型各建一个供应商。"""
    store = InMemoryModelHubStore()
    cipher = new_cipher()
    cache = oauth_cache or OAuth2TokenCache(cipher=cipher)
    runner = DocumentParseJobRunner(
        JobRunnerDeps(
            store=store,
            cipher=cipher,
            key_pool=key_pool,
            oauth_cache=cache,
            host_resolver=_public_resolver,
            transport_override=transport,
        )
    )
    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        host_resolver=_public_resolver,
        transport_override=transport,
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher, doc_jobs=runner)
    env = BaiduEnv(svc, store, runner, cache, [], {})
    for model_name in models:
        if separate_providers or not env.provider_ids:
            provider = await svc.create_provider(
                ProviderCreateIn(
                    preset_key="baidu-aip",
                    name=f"百度文档解析-{len(env.provider_ids)}",
                    initial_api_key=CREDENTIAL_JSON,
                    rate_limits={"rpm": 120},
                )
            )
            env.provider_ids.append(provider.id)
        created = await svc.create_model(
            ModelCreateIn(
                provider_id=env.provider_ids[-1],
                category=ModelCategory.OCR_DOC,
                model_name=model_name,
                display_name=model_name,
                pricing=PricingConfigIn(unit_price_cny=PAGE_PRICE_CNY, unit_scale=1.0),
                api_options=dict(api_options or {}),
            )
        )
        env.model_ids[model_name] = created.id
    return env


def assert_no_secrets(*texts: str) -> None:
    for text in texts:
        for secret in SECRETS:
            assert secret not in text, f"文本泄露了密钥片段: {secret[:6]}…"
