"""store-checker 的 HTTP 服务，和 store-worker 这头的客户端（docs/design/store-v1.md 4.1、4.6）。"""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import AsyncIterator

import httpx
import pytest

from app.checker import service
from app.checker.contracts import CHECKERS, PACKAGE_MAX_BYTES, CheckReport, InspectedOut
from app.checker.report import REPORT_MAX_BYTES, CheckFailedError, CheckTimeoutError
from app.checker.runner import HttpCheckRunner, LocalCheckRunner, build_check_runner
from tests.conftest import make_settings
from tests.support.checks import checker_settings
from tests.support.fakes import checker_result
from tests.support.packages import function_package

pytestmark = pytest.mark.unit

BASE_URL = "http://checker.test:8003"
SKIP_ALL = "guarddog,gitleaks,skill-scanner"
INSPECTED = InspectedOut(manifest={}, risk="L0", permissions={}, permissions_sha256="0" * 64)
REPORT = CheckReport(results=[checker_result(name) for name in CHECKERS], inspected=INSPECTED)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = service.create_app(checker_settings(checker_skip=SKIP_ALL))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as active:
        yield active


# ---- 服务


async def test_healthz(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_real_check_goes_through_both_ends() -> None:
    """客户端 → 服务 → 检查进程，拿回八项的报告。"""
    app = service.create_app(checker_settings(checker_skip=SKIP_ALL))
    http = HttpCheckRunner(BASE_URL, 60, transport=httpx.ASGITransport(app=app))
    report = await http.run(function_package())
    assert report.is_complete()
    assert report.passed()


@pytest.mark.security
@pytest.mark.parametrize("streamed", [False, True])
async def test_oversized_body_is_refused(
    streamed: bool, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不管有没有 Content-Length，读到上限就停，检查进程不会起来。"""

    async def fail(*_: object) -> CheckReport:
        raise AssertionError("不该起检查进程")

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(9):
            yield bytes(1024 * 1024)

    monkeypatch.setattr(service, "check_in_process", fail)
    content = chunks() if streamed else bytes(PACKAGE_MAX_BYTES + 1)
    response = await client.post("/v1/checks", content=content)
    assert (response.status_code, response.json()["code"]) == (413, "PACKAGE_TOO_LARGE")


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (CheckTimeoutError("检查超过 240 秒没有跑完"), 504, "CHECK_TIMEOUT"),
        (CheckFailedError("检查进程出错退出（1）"), 500, "CHECK_FAILED"),
    ],
)
async def test_no_outcome_is_a_server_error(
    error: Exception,
    status: int,
    code: str,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*_: object) -> CheckReport:
        raise error

    monkeypatch.setattr(service, "check_in_process", fail)
    response = await client.post("/v1/checks", content=b"x")
    assert (response.status_code, response.json()["code"]) == (status, code)


async def test_at_most_two_checks_run_at_once(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = 0
    peak = 0

    async def count(*_: object) -> CheckReport:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return REPORT

    monkeypatch.setattr(service, "check_in_process", count)
    responses = await asyncio.gather(*(client.post("/v1/checks", content=b"x") for _ in range(6)))
    assert [response.status_code for response in responses] == [200] * 6
    assert peak == 2


async def test_there_is_nothing_else_to_reach(client: httpx.AsyncClient) -> None:
    for path in ("/docs", "/openapi.json", "/v1/checks"):
        assert (await client.get(path)).status_code in {404, 405}


# ---- 客户端


def answer(status: int, body: str | bytes = b"", **headers: str) -> httpx.Response:
    data = body.encode() if isinstance(body, str) else body
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return httpx.Response(status, headers=named, stream=httpx.ByteStream(data))


async def test_client_sends_the_raw_package() -> None:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer(200, REPORT.model_dump_json())

    http = HttpCheckRunner(f"{BASE_URL}/", 5, transport=httpx.MockTransport(record))
    assert await http.run(b"package") == REPORT
    [request] = seen
    assert (request.method, str(request.url)) == ("POST", f"{BASE_URL}/v1/checks")
    assert request.content == b"package"
    assert request.headers["content-type"] == "application/octet-stream"


PARTIAL = CheckReport(results=REPORT.results[:-1], inspected=INSPECTED)


@pytest.mark.security
@pytest.mark.parametrize(
    "response",
    [
        answer(500, REPORT.model_dump_json()),
        answer(413),
        answer(302, location="http://other.example.test/"),
        answer(200, b"not json"),
        answer(200, b"{}"),
        # 少了一项：不能当作通过
        answer(200, PARTIAL.model_dump_json()),
        answer(200, b" " * (REPORT_MAX_BYTES + 1)),
        # 没要压缩的，来了也不解压
        answer(200, gzip.compress(REPORT.model_dump_json().encode()), content_encoding="gzip"),
    ],
    ids=["500", "413", "redirect", "not-json", "no-fields", "missing", "too-large", "gzip"],
)
async def test_unusable_response_is_raised(response: httpx.Response) -> None:
    http = HttpCheckRunner(BASE_URL, 5, transport=httpx.MockTransport(lambda _: response))
    with pytest.raises(CheckFailedError):
        await http.run(b"x")


async def test_unreachable_service_is_raised() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    http = HttpCheckRunner(BASE_URL, 5, transport=httpx.MockTransport(refuse))
    with pytest.raises(CheckFailedError, match="连不上 store-checker"):
        await http.run(b"x")


async def test_slow_service_times_out() -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(60)
        return httpx.Response(200)

    http = HttpCheckRunner(BASE_URL, 0.05, transport=httpx.MockTransport(hang))
    with pytest.raises(CheckTimeoutError):
        await http.run(b"x")


# ---- 选哪一种


def test_url_selects_the_service() -> None:
    settings = make_settings(checker_url=BASE_URL, checker_timeout_seconds=300)
    assert isinstance(build_check_runner(settings), HttpCheckRunner)


def test_without_url_checks_run_locally_in_development() -> None:
    assert isinstance(build_check_runner(make_settings()), LocalCheckRunner)


@pytest.mark.security
def test_production_never_checks_in_the_worker() -> None:
    settings = make_settings().model_copy(update={"app_env": "prod"})
    with pytest.raises(ValueError, match="STORE_CHECKER_URL"):
        build_check_runner(settings)
