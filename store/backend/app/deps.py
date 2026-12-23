"""接口共用的依赖：数据库会话、应用级的部件、限流。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import StoreSettings
from app.storage import PackageStorage

UNKNOWN_IP = "unknown"


def app_settings(request: Request) -> StoreSettings:
    return cast(StoreSettings, request.app.state.settings)


def session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return cast(async_sessionmaker[AsyncSession], request.app.state.db.session_factory)


def package_storage(request: Request) -> PackageStorage:
    return cast(PackageStorage, request.app.state.storage)


async def db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """一个请求一个事务：正常返回时提交，抛异常时回滚，都在响应发出之前。"""
    async with session_factory(request)() as session, session.begin():
        yield session


def client_ip(request: Request) -> str:
    """uvicorn 按 FORWARDED_ALLOW_IPS 处理过 X-Forwarded-For 以后的地址。"""
    return request.client.host if request.client is not None else UNKNOWN_IP


SettingsDep = Annotated[StoreSettings, Depends(app_settings)]
# scope 默认是 request，响应发出以后才提交：提交失败时客户端已经收到成功了
SessionDep = Annotated[AsyncSession, Depends(db_session, scope="function")]
FactoryDep = Annotated[async_sessionmaker[AsyncSession], Depends(session_factory)]
StorageDep = Annotated[PackageStorage, Depends(package_storage)]
