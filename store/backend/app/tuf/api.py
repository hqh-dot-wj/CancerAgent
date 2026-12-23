"""签名状态和立即重签（docs/design/store-v1.md 4.9）。

store-api 没有签名密钥，重签是投递任务，由 store-worker 做。
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.accounts.deps import AdminAccount
from app.deps import SessionDep
from app.tuf.schemas import SigningStatusOut
from app.tuf.status import load_signing_status, request_resign

router = APIRouter(prefix="/admin/signing", tags=["signing"])


@router.get("")
async def get_signing(*, admin: AdminAccount, session: SessionDep) -> SigningStatusOut:
    return await load_signing_status(session)


@router.post("/resign", status_code=status.HTTP_202_ACCEPTED)
async def resign(*, admin: AdminAccount, session: SessionDep) -> SigningStatusOut:
    return await request_resign(session, admin.actor())
