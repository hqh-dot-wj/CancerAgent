"""线上版本对绑定、HTTP 凭据的引用（docs/design/toolhub-v1.md 7.3）。

toolhub 不依赖 agent：「还在被线上版本使用」由 agent 告诉 toolhub。
agent 在 app/agent/binding_refs.py 实现 ToolhubReferenceSource，
create_app 里登记到 app.state.toolhub_references。写法照 model_hub 的引用登记。
只查各智能体的当前版本；查询为空时不查库。

用到的地方：删除绑定、从绑定里去掉操作、删除 HTTP 凭据（被引用时 409，扩展成员 references）；
删除工具（任一绑定被引用时 409）；停用工具（只在确认弹窗里显示受影响的智能体数）；
工具详情的「引用」页签：用到这个工具的全部智能体，当前版本没在用的绑定也列出，
名字用 agent_names 取。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["ToolhubReference", "ToolhubReferenceRegistry", "ToolhubReferenceSource"]


@dataclass(frozen=True, slots=True)
class ToolhubReference:
    kind: Literal["binding", "http_credential"]
    target_id: str  # binding_id 或 credential_id
    agent_id: str
    agent_name: str
    agent_version_id: str
    version: int
    operations: tuple[str, ...] | None  # 工具节点用到的操作；None 表示智能体节点整体使用


class ToolhubReferenceSource(Protocol):
    async def find_references(
        self,
        session: AsyncSession,
        *,
        binding_ids: Sequence[str] = (),
        credential_ids: Sequence[str] = (),
    ) -> list[ToolhubReference]: ...

    async def agent_names(self, session: AsyncSession, agent_ids: Sequence[str]) -> dict[str, str]:
        """智能体 ID → 名称，只含没删除的。"""
        ...


class ToolhubReferenceRegistry:
    """引用源的登记表。没有登记任何源时（只装了 toolhub 的测试应用）一律查不到引用。"""

    def __init__(self) -> None:
        self._sources: list[ToolhubReferenceSource] = []

    def register(self, source: ToolhubReferenceSource) -> None:
        self._sources.append(source)

    async def find_all(
        self,
        session: AsyncSession,
        *,
        binding_ids: Sequence[str] = (),
        credential_ids: Sequence[str] = (),
    ) -> list[ToolhubReference]:
        if not binding_ids and not credential_ids:
            return []
        found: list[ToolhubReference] = []
        for source in self._sources:
            found.extend(
                await source.find_references(
                    session, binding_ids=binding_ids, credential_ids=credential_ids
                )
            )
        return found

    async def agent_names(self, session: AsyncSession, agent_ids: Sequence[str]) -> dict[str, str]:
        """智能体 ID → 名称；查不到（已删除，或没有登记引用源）的不出现。"""
        if not agent_ids:
            return {}
        names: dict[str, str] = {}
        for source in self._sources:
            names.update(await source.agent_names(session, agent_ids))
        return names
