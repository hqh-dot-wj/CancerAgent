"""名称的规范化与校验（app.iam.schemas.names）：显示名、部门名、角色名、角色描述共用一份规则。

- NFC 后去首尾空白，入库的是规范化后的值，唯一约束按它比较（「é」的两种编码重名）；
  全角标点、全角字母保持原样，中文名称里的「（）：」不会变成半角；
- 不可见字符与控制字符（Cc、Cf、Zl、Zp、Co、Cs）一律 422，报错列出码位；
- 部门名不能含斜杠与形似斜杠的字符；角色描述允许换行；
- 长度上限按规范化之后的长度算。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.iam.api.roles import router as roles_router
from app.iam.schemas.groups import GROUP_NAME_MAX_LENGTH, GroupCreateIn, GroupUpdateIn
from app.iam.schemas.names import normalize_group_name, normalize_name
from app.iam.schemas.roles import RoleCreateIn, RoleUpdateIn
from app.iam.schemas.users import UserCreateIn, UserUpdateIn
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_roles_support import ROLES_URL
from tests.helpers.iam_users_support import (
    GROUP_ADMIN,
    GROUPS_URL,
    ROUTERS,
    group_url,
    user_url,
)

pytestmark = pytest.mark.unit

# 每个违规类别各一个：零宽空格、双向覆盖、BOM（Cf）；制表、换行、DEL、C1（Cc）；行、段分隔符；
# 私用区；单独的代理码位（JSON 里能写出来，Python 字符串也能装）
INVISIBLE = {
    "U+200B": "\u200b",
    "U+202E": "\u202e",
    "U+2066": "\u2066",
    "U+FEFF": "\ufeff",
    "U+00AD": "\u00ad",
    "U+0009": "\t",
    "U+000A": "\n",
    "U+007F": "\x7f",
    "U+0085": "\x85",
    "U+2028": "\u2028",
    "U+2029": "\u2029",
    "U+E000": "\ue000",
    "U+D800": "\ud800",
}
SLASHES = ["/", "\uff0f", "\u2044", "\u2215", "\u29f8", "\u2571"]


# ---------------------------------------------------------------- 规则本身


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  运营  ", "运营"),
        ("\u3000张三\u3000", "张三"),  # 全角空格也算首尾空白
        ("e\u0301", "é"),  # 组合字符合成一个
        ("研发 平台", "研发 平台"),
        # 全角、兼容写法保持用户输入的样子
        ("市场部（华东）：一组", "市场部（华东）：一组"),
        ("ＡＢＣ", "ＡＢＣ"),
        ("ｶﾀｶﾅ", "ｶﾀｶﾅ"),
        ("㍿", "㍿"),
    ],
)
def test_normalize_name_nfc_and_strip(raw: str, expected: str) -> None:
    assert normalize_name(raw) == expected


@pytest.mark.parametrize("code_point", list(INVISIBLE))
def test_invisible_and_control_characters_are_rejected(code_point: str) -> None:
    with pytest.raises(ValueError, match=code_point.replace("+", r"\+")):
        normalize_name(f"超级{INVISIBLE[code_point]}管理员")


def test_error_lists_at_most_five_distinct_code_points() -> None:
    with pytest.raises(ValueError) as info:
        normalize_name("a\u200b\u200bb\u200c\u200d\u2060\u2066\u2067c")
    message = str(info.value)
    assert "U+200B、U+200C、U+200D、U+2060、U+2066" in message
    assert "U+2067" not in message


def test_multiline_allows_line_breaks_only() -> None:
    assert normalize_name("第一行\r\n第二行\r第三行\n", multiline=True) == "第一行\n第二行\n第三行"
    for bad in ("\t", "\u2028", "\u200b", "\x0b"):
        with pytest.raises(ValueError, match="不可见字符"):
            normalize_name(f"第一行{bad}第二行", multiline=True)


@pytest.mark.parametrize("slash", SLASHES)
def test_group_name_rejects_slashes_and_lookalikes(slash: str) -> None:
    with pytest.raises(ValueError, match="斜杠"):
        normalize_group_name(f"研发中心 {slash} 平台部")


def test_group_name_runs_the_common_rule_first() -> None:
    assert normalize_group_name(" 平台部\u3000") == "平台部"
    with pytest.raises(ValueError, match="U\\+200B"):
        normalize_group_name("平台\u200b部")


# ---------------------------------------------------------------- 套在请求模型上


NAME_FIELDS: list[tuple[type[BaseModel], str, dict[str, Any]]] = [
    (UserCreateIn, "display_name", {"username": "bob1"}),
    (UserUpdateIn, "display_name", {}),
    (GroupCreateIn, "name", {}),
    (GroupUpdateIn, "name", {}),
    (RoleCreateIn, "name", {}),
    (RoleUpdateIn, "name", {}),
    (RoleCreateIn, "description", {"name": "运营"}),
    (RoleUpdateIn, "description", {}),
]


def field_id(case: tuple[type[BaseModel], str, dict[str, Any]]) -> str:
    return f"{case[0].__name__}.{case[1]}"


@pytest.mark.parametrize("case", NAME_FIELDS, ids=field_id)
def test_every_name_field_is_normalized(case: tuple[type[BaseModel], str, dict[str, Any]]) -> None:
    model, name, extra = case
    assert getattr(model(**extra, **{name: " cafe\u0301\u3000"}), name) == "café"
    with pytest.raises(ValidationError) as info:
        model(**extra, **{name: "管理员\u202e"})
    [error] = info.value.errors()
    assert error["loc"] == (name,)
    assert "U+202E" in error["msg"]


@pytest.mark.parametrize(
    ("model", "extra"), [(UserUpdateIn, {}), (GroupUpdateIn, {}), (RoleUpdateIn, {})]
)
def test_omitted_fields_stay_none(model: type[BaseModel], extra: dict[str, Any]) -> None:
    built = model(**extra)
    assert all(getattr(built, name, None) is None for name in ("display_name", "name"))


def test_role_description_keeps_line_breaks_but_names_do_not() -> None:
    role = RoleCreateIn(name="运营", description="负责：\r\n- 日报、周报。\r\n")
    assert role.description == "负责：\n- 日报、周报。"
    with pytest.raises(ValidationError):
        RoleCreateIn(name="运\n营")


def test_group_models_reject_slashes() -> None:
    for build in (GroupCreateIn, GroupUpdateIn):
        with pytest.raises(ValidationError, match="斜杠"):
            build(name="研发中心/平台部")


@pytest.mark.parametrize(
    "build",
    [
        lambda name: GroupCreateIn(name=name),
        lambda name: RoleCreateIn(name=name[:64]),
    ],
)
def test_blank_after_normalization_is_too_short(build: Callable[[str], BaseModel]) -> None:
    with pytest.raises(ValidationError) as info:
        build(" \u3000 ")
    assert info.value.errors()[0]["type"] == "string_too_short"


def test_length_limit_applies_after_normalization() -> None:
    fits = "x" * GROUP_NAME_MAX_LENGTH
    assert GroupCreateIn(name=fits).name == fits
    # e 加组合重音合成一个字：原文多一个字符，规范化后正好到上限
    composed = GroupCreateIn(name="x" * (GROUP_NAME_MAX_LENGTH - 1) + "e\u0301").name
    assert len(composed) == GROUP_NAME_MAX_LENGTH
    with pytest.raises(ValidationError) as info:
        GroupCreateIn(name="x" * GROUP_NAME_MAX_LENGTH + "e\u0301")
    assert info.value.errors()[0]["type"] == "string_too_long"


def test_non_strings_still_fail_type_check() -> None:
    with pytest.raises(ValidationError) as info:
        RoleCreateIn.model_validate({"name": 123})
    assert info.value.errors()[0]["type"] == "string_type"


# ---------------------------------------------------------------- 接口


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(roles_router, *ROUTERS, settings=test_settings) as harness:
        yield harness


@pytest.fixture
async def root(h: IamTestApp) -> LoggedIn:
    return await h.login_as("root", super_admin=True)


async def test_api_rejects_with_422_validation_error(root: LoggedIn) -> None:
    resp = await root.client.post(GROUPS_URL, json={"name": "研发中心 / 平台部"})
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert resp.json()["code"] == "VALIDATION_ERROR"
    assert "斜杠" in resp.json()["detail"]
    resp = await root.client.post(ROLES_URL, json={"name": "超级管理员\u200b"})
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "U+200B" in resp.json()["detail"]


async def test_stored_names_are_normalized(h: IamTestApp, root: LoggedIn) -> None:
    group = await root.client.post(GROUPS_URL, json={"name": " cafe\u0301 "})
    assert group.json()["name"] == "café"
    renamed = await root.client.patch(
        group_url(group.json()["id"]), json={"name": "市场部（华东）"}
    )
    assert renamed.json()["name"] == "市场部（华东）"
    body = {"name": "运营：日报", "description": "a\r\nb"}
    role = await root.client.post(ROLES_URL, json=body)
    assert (role.json()["name"], role.json()["description"]) == ("运营：日报", "a\nb")
    bob = await h.create_user("bob")
    resp = await root.client.patch(user_url(bob.id), json={"display_name": "张三\u3000"})
    assert resp.status_code == HTTPStatus.OK, resp.text
    stored = await h.store.get_user(bob.id)
    assert stored is not None
    assert stored.display_name == "张三"


async def test_uniqueness_is_checked_on_normalized_names(h: IamTestApp, root: LoggedIn) -> None:
    # 先建预组合的 é，再用「e + 组合重音」建同名的：规范化后相同，算重名
    assert (await root.client.post(GROUPS_URL, json={"name": "café"})).is_success
    resp = await root.client.post(GROUPS_URL, json={"name": "cafe\u0301"})
    assert resp.json()["code"] == "GROUP_NAME_TAKEN"
    assert (await root.client.post(ROLES_URL, json={"name": "运营 é"})).is_success
    resp = await root.client.post(ROLES_URL, json={"name": "运营 e\u0301"})
    assert resp.status_code == HTTPStatus.CONFLICT
    admin = await h.login_as("admin", permissions=GROUP_ADMIN)
    assert (await admin.client.post(GROUPS_URL, json={"name": "café\u200b"})).status_code == (
        HTTPStatus.UNPROCESSABLE_ENTITY
    )
