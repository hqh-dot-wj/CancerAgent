"""技能的说明、脚本、文件共用的依赖（docs/design/store-v1.md 第 10 节），和共用的两件事：

- 脱敏名单：一次会话里的技能共用工作区，一个技能的脚本能把密钥写进文件，再由另一个的脚本打印出来，
  所以脚本的输出、工作区里的文件都用这个智能体绑的全部技能的密钥来脱敏，不只这次发出去的；
- 错误码：skills/errors.py 的异常换成 Stop。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass

from app.core.crypto import CryptoError
from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.call_effects import DEADLINE_PASSED, Stop
from app.toolhub.execution.config_secrets import config_secrets
from app.toolhub.execution.package_reading import PackageReader
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.executor.redact import Redactor
from app.toolhub.packages.manifests import config_schema_of
from app.toolhub.repo.skills import SkillConfigRow, load_skill_configs
from app.toolhub.skills.errors import DeadlinePassedError, SkillArgumentsError, SkillError
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.sessions import SkillSessions

__all__ = ["SkillBase", "stop_of"]

logger = logging.getLogger(__name__)


def stop_of(error: SkillError) -> Stop:
    if isinstance(error, DeadlinePassedError):
        return DEADLINE_PASSED
    if isinstance(error, SkillArgumentsError):
        return Stop(CallErrorCode.TOOL_ARGUMENTS_INVALID, str(error))
    return Stop(CallErrorCode.TOOL_FAILED, str(error))


@dataclass(frozen=True, slots=True)
class SkillBase:
    execution: ExecutionBase
    packages: PackageReader
    objects: SkillObjects
    sessions: SkillSessions

    async def redactor(self, agent_id: str, sent: Iterable[str] = ()) -> Redactor:
        """sent 是这次发出去的密钥。"""
        async with self.execution.reader.read() as (session, _):
            skills = await load_skill_configs(session, agent_id)
        return Redactor({*sent, *(value for skill in skills for value in self._secrets(skill))})

    def _secrets(self, skill: SkillConfigRow) -> Iterable[str]:
        """解不开的跳过：发不给脚本，也就不会写进工作区。"""
        schema = config_schema_of(skill.manifest)
        try:
            return config_secrets(self.execution.cipher, skill.tool, skill.binding, schema).values()
        except (CryptoError, ValueError):
            logger.error("toolhub.skill.secret_unreadable", extra={"tool": skill.tool.id})
            return ()
