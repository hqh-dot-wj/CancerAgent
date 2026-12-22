"""资源守卫的越权测试：404 / 403 / 放行，以及请求里的参数、请求头绕不过守卫。

每个用例只挂一个测试路由；替换 get_bound_resources（假解析器）、get_iam_store（只实现
list_max_grant_levels 的假存储）、get_audit_sink（MemoryAuditSink），登录人直接注入。

不用 from __future__ import annotations：测试路由的 Annotated 依赖引用了局部变量 guard，
注解必须在定义时求值，FastAPI 才认得出它是依赖。
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any, cast

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, register_error_handlers
from app.iam.deps import (
    get_audit_sink,
    get_iam_store,
    get_session_store,
    guard_label,
    resolve_principal,
)
from app.iam.permissions import (
    EVERYONE,
    Level,
    ResourceType,
    Subject,
    SubjectType,
    resource_actions,
)
from app.iam.ports import GrantRecord, GrantStore
from app.iam.principal import Principal
from app.iam.resource_deps import (
    AuthorizedResource,
    authorize_resource,
    batch_allowed_actions,
    require_listed_resource,
    require_path_resource,
    require_resource,
)
from app.iam.resources import (
    BoundResources,
    ResourceRef,
    ResourceRegistry,
    ResourceResolver,
    get_bound_resources,
)
from tests.helpers.audit_memory import MemoryAuditSink

pytestmark = pytest.mark.security

KB = ResourceType.KNOWLEDGE_BASE
AGENT = ResourceType.AGENT
TOOL = ResourceType.TOOL
ME = "u_me"
OWNER = "u_owner"
NOW = datetime(2026, 12, 20, tzinfo=UTC)
KB_1 = ResourceRef(KB, "kb_1", owner_id=OWNER, name="产品手册")
TOOL_1 = ResourceRef(TOOL, "tool_1", owner_id=None, name="搜索")
KB_ALL = sorted(resource_actions(KB))

EDIT_KB = require_resource(KB, "kb_id", "edit")
DELETE_KB = require_resource(KB, "kb_id", "delete")
LISTED_KB = require_listed_resource(KB, "kb_id")
GRANT_ANY = require_path_resource("resource_type", "resource_id", "grant")
TRANSFER_ANY = require_path_resource("resource_type", "resource_id", "transfer")
GENERIC_PATH = "/resources/{resource_type}/{resource_id}/grants"


# ---------------------------------------------------------------- 假对象


class FakeGrantStore:
    """只实现资源守卫用到的 list_max_grant_levels，语义与 GrantStore 协议一致。"""

    def __init__(self, grants: Iterable[GrantRecord] = ()) -> None:
        self.grants = list(grants)
        self.calls: list[tuple[ResourceType, tuple[str, ...]]] = []

    async def list_max_grant_levels(
        self,
        resource_type: ResourceType,
        resource_ids: Collection[str],
        subjects: Collection[Subject],
    ) -> dict[str, Level]:
        self.calls.append((resource_type, tuple(resource_ids)))
        ids, wanted = set(resource_ids), set(subjects)
        best: dict[str, Level] = {}
        for g in self.grants:
            if g.resource_type == resource_type and g.resource_id in ids and g.subject in wanted:
                best[g.resource_id] = max(best.get(g.resource_id, g.level), g.level)
        return best


class FakeResolver:
    def __init__(self, *refs: ResourceRef) -> None:
        self.refs = {ref.resource_id: ref for ref in refs}
        self.lookups: list[str] = []

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        self.lookups.append(resource_id)
        return self.refs.get(resource_id)

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        self.refs[resource_id] = replace(self.refs[resource_id], owner_id=new_owner_id)

    async def count_owned(self, owner_id: str) -> int:
        return sum(1 for ref in self.refs.values() if ref.owner_id == owner_id)

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        owned = [rid for rid, ref in self.refs.items() if ref.owner_id == owner_id]
        for rid in owned:
            self.refs[rid] = replace(self.refs[rid], owner_id=new_owner_id)
        return owned


def who(
    *codes: str,
    groups: Iterable[str] = ("g_leaf", "g_root"),
    super_admin: bool = False,
    must_change_password: bool = False,
) -> Principal:
    return Principal(
        user_id=ME,
        username=ME,
        display_name="我",
        permissions=frozenset(codes),
        group_ids=frozenset(groups),
        is_super_admin=super_admin,
        must_change_password=must_change_password,
    )


def grant(
    subject: Subject, level: Level, rid: str = "kb_1", rtype: ResourceType = KB
) -> GrantRecord:
    return GrantRecord(rtype, rid, subject, level, granted_by=OWNER, granted_at=NOW)


def user(uid: str) -> Subject:
    return Subject(SubjectType.USER, uid)


def group(gid: str) -> Subject:
    return Subject(SubjectType.GROUP, gid)


class Harness:
    """只挂一个测试路由的应用。resolvers 不给时只注册知识库（refs 为其中的资源）。"""

    def __init__(
        self,
        guard: Callable[..., Any] = EDIT_KB,
        *,
        principal: Principal | None,
        grants: Iterable[GrantRecord] = (),
        refs: Iterable[ResourceRef] = (KB_1,),
        resolvers: Mapping[ResourceType, ResourceResolver] | None = None,
        path: str = "/kbs/{kb_id}",
    ) -> None:
        self.store = FakeGrantStore(grants)
        self.resolver = FakeResolver(*refs)
        self.audit = MemoryAuditSink()
        self.app = FastAPI()
        register_error_handlers(self.app)

        @self.app.get(path)
        async def probe(auth: Annotated[AuthorizedResource, Depends(guard)]) -> dict[str, Any]:
            return {
                "id": auth.ref.resource_id,
                "my_actions": sorted(auth.actions),
                "granted": auth.granted,
            }

        bound = BoundResources({KB: self.resolver} if resolvers is None else resolvers)
        self.app.dependency_overrides[get_bound_resources] = lambda: bound
        self.app.dependency_overrides[get_iam_store] = lambda: self.store
        self.app.dependency_overrides[get_audit_sink] = lambda: self.audit
        if principal is not None:
            self.app.dependency_overrides[resolve_principal] = lambda: principal

    async def get(self, url: str = "/kbs/kb_1", **kwargs: Any) -> httpx.Response:
        # 接线错误要以 500 响应出现，而不是在测试里直接抛出
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get(url, **kwargs)


def problem(resp: httpx.Response) -> tuple[int, str, str]:
    body = resp.json()
    return body["status"], body["code"], body["title"]


def bare_request(path: str = "/svc/bind") -> Request:
    """服务层调用 authorize_resource 时的请求（没有匹配到的路由）。"""
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [],
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


# ---------------------------------------------------------------- 404：资源对他「不存在」


async def test_unregistered_type_is_404() -> None:
    h = Harness(principal=who(), resolvers={})
    resp = await h.get()
    assert problem(resp) == (HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", "资源不存在")
    assert h.store.calls == []
    assert h.audit.all_rows() == []


async def test_missing_resource_is_404() -> None:
    h = Harness(principal=who())
    resp = await h.get("/kbs/kb_missing")
    assert problem(resp) == (HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", "资源不存在")
    assert h.resolver.lookups == ["kb_missing"]
    assert h.store.calls == []


async def test_no_actions_is_indistinguishable_from_missing() -> None:
    h = Harness(principal=who(), grants=[grant(user("u_peer"), Level.MANAGE)])
    hidden = await h.get("/kbs/kb_1")
    missing = await h.get("/kbs/kb_missing")
    assert hidden.status_code == HTTPStatus.NOT_FOUND
    assert problem(hidden) == problem(missing)
    assert h.audit.all_rows() == []


async def test_unauthenticated_is_401_before_any_lookup(test_settings: Settings) -> None:
    h = Harness(principal=None)
    h.app.state.settings = test_settings
    # 请求不带会话 Cookie，resolve_principal 在用到会话存储之前就返回 401
    h.app.dependency_overrides[get_session_store] = lambda: None
    resp = await h.get()
    assert resp.status_code == HTTPStatus.UNAUTHORIZED
    assert h.resolver.lookups == []
    assert h.store.calls == []


async def test_pending_password_change_is_403_before_any_lookup() -> None:
    h = Harness(principal=who(super_admin=True, must_change_password=True))
    resp = await h.get()
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert h.resolver.lookups == []


# ---------------------------------------------------------------- 403：有别的动作，缺所需动作


async def test_missing_action_is_403_and_audited() -> None:
    h = Harness(principal=who(), grants=[grant(user(ME), Level.VIEW)])
    resp = await h.get()
    assert problem(resp) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "没有权限执行此操作")
    assert h.audit.rows == []
    (row,) = h.audit.detached_rows
    assert (row.action, row.category, row.outcome) == ("authz.denied", "authz", "denied")
    assert row.error_code == "PERMISSION_DENIED"
    # 资源写进审计行的资源列，按资源筛审计才查得到这条拒绝
    assert (row.resource_type, row.resource_id) == ("knowledge_base", "kb_1")
    assert row.summary == {"method": "GET", "path": "/kbs/{kb_id}", "action": "edit"}


async def test_denials_on_different_resources_are_throttled_separately() -> None:
    """同一路由上不同资源的拒绝各记一条，不会被限流合并成一条。"""
    h = Harness(principal=who(), grants=[grant(user(ME), Level.VIEW)])
    assert (await h.get()).status_code == HTTPStatus.FORBIDDEN
    assert (await h.get()).status_code == HTTPStatus.FORBIDDEN
    assert len(h.audit.detached_rows) == 1
    assert len(h.audit.denied_keys) == 1
    (key,) = h.audit.denied_keys
    assert key.endswith(":knowledge_base:kb_1")


async def test_manage_any_can_delete_but_cannot_edit() -> None:
    admin = who("knowledge.manage_any")
    edit = Harness(EDIT_KB, principal=admin)
    assert (await edit.get()).status_code == HTTPStatus.FORBIDDEN
    delete = Harness(DELETE_KB, principal=admin)
    resp = await delete.get()
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["my_actions"] == ["delete", "grant", "transfer"]


async def test_manager_cannot_delete() -> None:
    h = Harness(DELETE_KB, principal=who(), grants=[grant(user(ME), Level.MANAGE)])
    assert (await h.get()).status_code == HTTPStatus.FORBIDDEN


# ---------------------------------------------------------------- 详情页基本信息：有任一动作就放行


async def test_listed_guard_lets_manage_any_open_the_detail() -> None:
    """只有 manage_any 的人没有 view，也能拿到基本信息去授权、删除；不记拒绝审计。"""
    h = Harness(LISTED_KB, principal=who("knowledge.manage_any"))
    resp = await h.get()
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["my_actions"] == ["delete", "grant", "transfer"]
    assert h.audit.detached_rows == []


@pytest.mark.parametrize("level", [Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE])
async def test_listed_guard_passes_every_grant_level(level: Level) -> None:
    h = Harness(LISTED_KB, principal=who(), grants=[grant(group("g_root"), level)])
    resp = await h.get()
    assert resp.status_code == HTTPStatus.OK
    assert "view" in resp.json()["my_actions"]


async def test_listed_guard_hides_what_is_not_listed() -> None:
    stranger = Harness(LISTED_KB, principal=who())
    status, code, _ = problem(await stranger.get())
    assert (status, code) == (HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
    missing = Harness(LISTED_KB, principal=who(super_admin=True))
    assert (await missing.get("/kbs/kb_404")).status_code == HTTPStatus.NOT_FOUND
    assert stranger.audit.detached_rows == []


def test_listed_guard_definition() -> None:
    assert guard_label(LISTED_KB) == "resource:knowledge_base:listed"
    with pytest.raises(ValueError):
        require_listed_resource(KB, "")


# ---------------------------------------------------------------- 放行


@pytest.mark.parametrize(
    ("grants", "granted", "actions"),
    [
        pytest.param([grant(user(ME), Level.EDIT)], 3, ["edit", "use", "view"], id="user"),
        pytest.param([grant(group("g_root"), Level.EDIT)], 3, ["edit", "use", "view"], id="dept"),
        pytest.param([grant(EVERYONE, Level.EDIT)], 3, ["edit", "use", "view"], id="everyone"),
        pytest.param(
            [grant(user(ME), Level.VIEW), grant(group("g_leaf"), Level.MANAGE)],
            4,
            ["edit", "grant", "use", "view"],
            id="highest-wins",
        ),
    ],
)
async def test_sufficient_grant_passes(
    grants: list[GrantRecord], granted: int, actions: list[str]
) -> None:
    h = Harness(principal=who(), grants=grants)
    resp = await h.get()
    assert resp.status_code == HTTPStatus.OK
    assert resp.json() == {"id": "kb_1", "my_actions": actions, "granted": granted}
    assert h.store.calls == [(KB, ("kb_1",))]


async def test_owner_gets_all_actions() -> None:
    h = Harness(principal=who(), refs=[replace(KB_1, owner_id=ME)])
    resp = await h.get()
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["my_actions"] == KB_ALL


async def test_super_admin_passes() -> None:
    h = Harness(principal=who(super_admin=True, groups=()))
    resp = await h.get()
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["my_actions"] == KB_ALL


# ---------------------------------------------------------------- 请求参数绕不过守卫

TAMPERED_QUERIES = [
    {"bypass": "true"},
    {"bypass_filter": "true"},
    {"owner_id": ME},
    {"user_id": OWNER},
    {"is_super_admin": "true"},
    {"action": "view"},
    {"level": "5"},
]
TAMPERED_HEADERS = {
    "X-User-Id": OWNER,
    "X-Admin-Actor": OWNER,
    "X-Admin-Token": "anything",
    "X-Bypass": "true",
}


@pytest.mark.parametrize("params", TAMPERED_QUERIES)
@pytest.mark.parametrize(
    ("grants", "status"),
    [
        pytest.param([], HTTPStatus.NOT_FOUND, id="stranger"),
        pytest.param([grant(user(ME), Level.VIEW)], HTTPStatus.FORBIDDEN, id="viewer"),
    ],
)
async def test_query_params_and_headers_cannot_bypass(
    params: dict[str, str], grants: list[GrantRecord], status: HTTPStatus
) -> None:
    h = Harness(principal=who(), grants=grants)
    plain = await h.get()
    tampered = await h.get(params=params, headers=TAMPERED_HEADERS)
    assert plain.status_code == tampered.status_code == status
    assert problem(tampered) == problem(plain)


@pytest.mark.parametrize(
    ("guard", "path"),
    [(EDIT_KB, "/kbs/{kb_id}"), (LISTED_KB, "/kbs/{kb_id}"), (GRANT_ANY, GENERIC_PATH)],
)
def test_guards_declare_no_request_parameters(guard: Callable[..., Any], path: str) -> None:
    h = Harness(guard, principal=who(), path=path)
    operation = h.app.openapi()["paths"][path]["get"]
    params = operation.get("parameters", [])
    assert [p for p in params if p["in"] != "path"] == []
    assert "requestBody" not in operation


# ---------------------------------------------------------------- 类型来自路径的通用守卫


def generic(principal: Principal, guard: Callable[..., Any] = GRANT_ANY, **kw: Any) -> Harness:
    resolvers = {KB: FakeResolver(KB_1), TOOL: FakeResolver(TOOL_1)}
    return Harness(guard, principal=principal, resolvers=resolvers, path=GENERIC_PATH, **kw)


@pytest.mark.parametrize(
    "url",
    [
        "/resources/no_such_type/kb_1/grants",
        "/resources/agent/kb_1/grants",  # 合法类型但未注册
        "/resources/knowledge_base/kb_missing/grants",
        "/resources/model/kb_1/grants",
    ],
)
async def test_generic_guard_404s(url: str) -> None:
    h = generic(who(super_admin=True))
    assert problem(await h.get(url)) == (HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", "资源不存在")


async def test_generic_guard_checks_the_resolved_resource() -> None:
    manager = generic(who(), grants=[grant(user(ME), Level.MANAGE)])
    ok = await manager.get("/resources/knowledge_base/kb_1/grants")
    assert ok.status_code == HTTPStatus.OK
    assert ok.json()["granted"] == Level.MANAGE
    editor = generic(who(), grants=[grant(user(ME), Level.EDIT)])
    assert (await editor.get("/resources/knowledge_base/kb_1/grants")).status_code == (
        HTTPStatus.FORBIDDEN
    )


async def test_generic_guard_on_type_without_the_action() -> None:
    # 工具没有「转移」：有别的动作按 403，什么都没有按 404
    tool_admin = generic(who("tool.manage"), TRANSFER_ANY)
    resp = await tool_admin.get("/resources/tool/tool_1/grants")
    assert resp.status_code == HTTPStatus.FORBIDDEN
    stranger = generic(who(), TRANSFER_ANY)
    assert (await stranger.get("/resources/tool/tool_1/grants")).status_code == (
        HTTPStatus.NOT_FOUND
    )


def test_generic_guard_definition_checks() -> None:
    assert guard_label(GRANT_ANY) == "resource:*:grant"
    with pytest.raises(ValueError):
        require_path_resource("resource_type", "resource_id", "bogus")
    with pytest.raises(ValueError):
        require_path_resource("", "resource_id", "grant")


# ---------------------------------------------------------------- 接线错误按 500 拒绝


async def test_route_without_the_path_param_fails_closed() -> None:
    h = Harness(principal=who(super_admin=True), path="/kbs/{other_id}")
    resp = await h.get("/kbs/kb_1")
    assert resp.status_code == HTTPStatus.INTERNAL_SERVER_ERROR


async def test_resolver_returning_another_type_fails_closed() -> None:
    agent = ResourceRef(AGENT, "kb_1", owner_id=ME)
    h = Harness(principal=who(super_admin=True), refs=[agent])
    resp = await h.get()
    assert resp.status_code == HTTPStatus.INTERNAL_SERVER_ERROR


# ---------------------------------------------------------------- 定义时校验与登记


def test_guard_is_registered_with_label() -> None:
    assert guard_label(EDIT_KB) == "resource:knowledge_base:edit"
    assert guard_label(DELETE_KB) == "resource:knowledge_base:delete"


@pytest.mark.parametrize(
    ("rtype", "action"),
    [(TOOL, "edit"), (KB, "publish"), (ResourceType.MODEL, "delete"), (KB, "bogus")],
)
def test_require_resource_rejects_unknown_action(rtype: ResourceType, action: str) -> None:
    with pytest.raises(ValueError):
        require_resource(rtype, "rid", action)


def test_require_resource_rejects_bad_definition() -> None:
    with pytest.raises(ValueError):
        require_resource(KB, "", "view")
    with pytest.raises(ValueError):
        require_resource(cast(ResourceType, "no_such_type"), "rid", "view")


# ---------------------------------------------------------------- 服务层与列表


async def test_authorize_resource_for_service_layer() -> None:
    store = cast(GrantStore, FakeGrantStore([grant(user(ME), Level.USE)]))
    audit = MemoryAuditSink()
    request = bare_request()
    actions = await authorize_resource(who(), store, KB_1, "use", request=request, audit=audit)
    assert actions == {"view", "use"}

    with pytest.raises(AppError) as denied:
        await authorize_resource(who(), store, KB_1, "edit", request=request, audit=audit)
    assert denied.value.status_code == HTTPStatus.FORBIDDEN
    (row,) = audit.detached_rows
    assert row.summary["path"] == "/svc/bind"
    assert row.summary["action"] == "edit"

    hidden = replace(KB_1, resource_id="kb_2")
    with pytest.raises(AppError) as missing:
        await authorize_resource(who(), store, hidden, "view", request=request, audit=audit)
    assert (missing.value.status_code, missing.value.code) == (
        HTTPStatus.NOT_FOUND,
        "RESOURCE_NOT_FOUND",
    )


async def test_authorize_resource_rejects_action_of_other_type() -> None:
    store = cast(GrantStore, FakeGrantStore())
    with pytest.raises(ValueError):
        await authorize_resource(
            who(super_admin=True),
            store,
            KB_1,
            "publish",
            request=bare_request(),
            audit=MemoryAuditSink(),
        )


async def test_batch_allowed_actions_uses_one_query() -> None:
    fake = FakeGrantStore(
        [grant(user(ME), Level.VIEW, rid="kb_2"), grant(EVERYONE, Level.USE, rid="kb_3")]
    )
    refs = [
        replace(KB_1, owner_id=ME),
        replace(KB_1, resource_id="kb_2"),
        replace(KB_1, resource_id="kb_3"),
        replace(KB_1, resource_id="kb_4"),
        replace(KB_1, resource_id="kb_2"),
    ]
    result = await batch_allowed_actions(who(), cast(GrantStore, fake), refs)
    assert result == {
        "kb_1": frozenset(KB_ALL),
        "kb_2": {"view"},
        "kb_3": {"view", "use"},
        "kb_4": frozenset(),
    }
    assert fake.calls == [(KB, ("kb_1", "kb_2", "kb_3", "kb_4"))]


async def test_batch_allowed_actions_manage_any_cannot_view() -> None:
    fake = FakeGrantStore()
    result = await batch_allowed_actions(
        who("knowledge.manage_any"), cast(GrantStore, fake), [KB_1]
    )
    assert result == {"kb_1": {"grant", "transfer", "delete"}}


async def test_batch_allowed_actions_edge_cases() -> None:
    fake = FakeGrantStore()
    store = cast(GrantStore, fake)
    assert await batch_allowed_actions(who(), store, []) == {}
    with pytest.raises(ValueError):
        await batch_allowed_actions(who(), store, [KB_1, ResourceRef(AGENT, "ag_1", owner_id=ME)])
    assert fake.calls == []


# ---------------------------------------------------------------- 注册表与请求级绑定


def test_registry_rejects_duplicate_registration() -> None:
    registry = ResourceRegistry()
    registry.register(KB, lambda session: FakeResolver())
    with pytest.raises(ValueError):
        registry.register(KB, lambda session: FakeResolver())
    with pytest.raises(ValueError):
        registry.register(cast(ResourceType, "knowledge_base"), lambda session: FakeResolver())
    assert registry.types() == (KB,)


async def test_get_bound_resources_without_registry_is_empty() -> None:
    request = Request({"type": "http", "app": FastAPI()})
    bound = await get_bound_resources(request, cast(AsyncSession, object()))
    assert len(bound) == 0
    assert bound.resolver(KB) is None


async def test_get_bound_resources_binds_registry_to_request_session() -> None:
    app = FastAPI()
    seen: list[object] = []
    resolver = FakeResolver(KB_1)

    def factory(session: AsyncSession) -> ResourceResolver:
        seen.append(session)
        return resolver

    registry = ResourceRegistry()
    registry.register(KB, factory)
    app.state.iam_resources = registry
    session = cast(AsyncSession, object())
    bound = await get_bound_resources(Request({"type": "http", "app": app}), session)
    assert seen == [session]
    assert bound.resolver(KB) is resolver
    assert bound.resolver(AGENT) is None
    assert (bound.types(), list(bound), bound.items()) == ((KB,), [KB], ((KB, resolver),))
    assert KB in bound
    assert AGENT not in bound


async def test_bound_resources_support_owner_cleanup_across_types() -> None:
    kb = FakeResolver(replace(KB_1, owner_id=ME), replace(KB_1, resource_id="kb_2"))
    agent = FakeResolver(ResourceRef(AGENT, "ag_1", owner_id=ME))
    bound = BoundResources({KB: kb, AGENT: agent})
    owned = {rtype: await resolver.count_owned(ME) for rtype, resolver in bound.items()}
    assert owned == {KB: 1, AGENT: 1}


def test_resource_ref_normalizes_type() -> None:
    ref = ResourceRef(cast(ResourceType, "knowledge_base"), "kb_1", owner_id=None)
    assert ref.resource_type is KB
    with pytest.raises(ValueError):
        ResourceRef(cast(ResourceType, "folder"), "f_1", owner_id=None)
