"""root 的草稿、签名和发布前的审查（docs/design/store-v1.md 5.1、5.5）。

root 三把离线密钥，门限 2；三个在线角色各一把，门限 1；六把都不相同。这里都是纯函数，不连数据库，
断网的机器上也能用。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from datetime import datetime

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from securesystemslib.signer import ECDSA_SHA2_NISTP256, Key, Signer, SSlibKey
from tuf.api.metadata import Metadata, Root

from app.enums import TufRole
from app.tuf.errors import RootRejectedError

ROOT_KEYS = 3
ROOT_THRESHOLD = 2
ONLINE_ROLES = (TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP)


def role_key_ids(root: Root, role: TufRole) -> list[str]:
    return list(root.get_delegated_role(role.value).keyids)


def online_key(root: Root, role: TufRole) -> Key:
    """在线角色只有一把密钥（review_roles 保证）。"""
    return root.get_key(role_key_ids(root, role)[0])


def _replace_keys(root: Root, role: TufRole, keys: Sequence[Key]) -> None:
    for key_id in role_key_ids(root, role):
        root.revoke_key(key_id, role.value)
    for key in keys:
        root.add_key(key, role.value)


def new_root(
    root_keys: Sequence[Key], online: Mapping[TufRole, Key], *, expires: datetime
) -> Metadata[Root]:
    """第一版 root 的草稿，还没有签名。"""
    missing = [role.value for role in ONLINE_ROLES if role not in online]
    if missing:
        raise RootRejectedError(f"第一版 root 还要给出 {'、'.join(missing)} 的密钥")
    root = Root(version=1, expires=expires)
    root.get_delegated_role(TufRole.ROOT.value).threshold = ROOT_THRESHOLD
    return _draft(root, root_keys, online)


def next_root(
    current: Root, root_keys: Sequence[Key], online: Mapping[TufRole, Key], *, expires: datetime
) -> Metadata[Root]:
    """下一版 root 的草稿：没给的密钥沿用现在的。只续期时两样都不给。"""
    root = deepcopy(current)
    root.version += 1
    root.expires = expires
    return _draft(root, root_keys, online)


def _draft(root: Root, root_keys: Sequence[Key], online: Mapping[TufRole, Key]) -> Metadata[Root]:
    if root_keys:
        _replace_keys(root, TufRole.ROOT, root_keys)
    for role, key in online.items():
        _replace_keys(root, role, [key])
    review_roles(root)
    return Metadata(root)


def _content_key_id(key: Key) -> str:
    """按公钥的内容算出来的 keyid，内容读不出来时为空串。"""
    try:
        return SSlibKey.from_crypto(load_pem_public_key(key.keyval["public"].encode())).keyid
    except (ValueError, UnsupportedAlgorithm):
        return ""


def _check_keys(root: Root, key_ids: Iterable[str]) -> None:
    """算法只用 ECDSA P-256，keyid 要和内容对得上。

    TUF 的客户端只按 keyid 数签名，不核对内容：同一把公钥换个 keyid 再列一次，就能算两份；内容换了、
    keyid 没换，靠 keyid 核对的人也发现不了。
    """
    for key_id in key_ids:
        key = root.keys.get(key_id)
        if key is not None and key.scheme != ECDSA_SHA2_NISTP256:
            raise RootRejectedError("密钥只能是 ECDSA P-256")
        if key is None or _content_key_id(key) != key_id:
            raise RootRejectedError("keyid 和公钥的内容对不上")


def review_roles(root: Root) -> None:
    """密钥的数量、门限、算法和 keyid，以及六把互不相同。"""
    if not root.consistent_snapshot:
        raise RootRejectedError("root 要打开 consistent_snapshot")
    root_role = root.get_delegated_role(TufRole.ROOT.value)
    if len(root_role.keyids) != ROOT_KEYS or root_role.threshold != ROOT_THRESHOLD:
        raise RootRejectedError(
            f"root 角色要有 {ROOT_KEYS} 把不同的离线密钥，门限 {ROOT_THRESHOLD}"
        )
    for role in ONLINE_ROLES:
        delegated = root.get_delegated_role(role.value)
        if len(delegated.keyids) != 1 or delegated.threshold != 1:
            raise RootRejectedError(f"{role.value} 要有一把在线密钥，门限 1")
    key_ids = [key_id for role in TufRole for key_id in role_key_ids(root, role)]
    if len(set(key_ids)) != len(key_ids):
        raise RootRejectedError("一把密钥只能给一个角色用")
    _check_keys(root, key_ids)


def missing_signatures(root: Metadata[Root], judge: Root) -> int:
    """按 judge 里 root 角色的密钥和门限，这份 root 还差几个有效的签名。"""
    result = judge.get_verification_result(TufRole.ROOT.value, root.signed_bytes, root.signatures)
    return result.missing


def sign_root(draft: Metadata[Root], signer: Signer, previous: Root | None) -> None:
    """加一个签名。同一把密钥再签一次只会换掉原来的签名，不会多算。密钥、门限不合规的不签。

    换掉离线密钥时，旧密钥只在上一版 root 里，要给出 previous 才认得它。
    """
    review_roles(draft.signed)
    known = set(role_key_ids(draft.signed, TufRole.ROOT))
    if previous is not None:
        if previous.version + 1 != draft.signed.version:
            raise RootRejectedError(f"--from 要给第 {draft.signed.version - 1} 版 root")
        known |= set(role_key_ids(previous, TufRole.ROOT))
    if signer.public_key.keyid not in known:
        raise RootRejectedError(
            "这把密钥不是 root 角色的；是上一版的旧密钥时，用 --from 给出上一版"
        )
    draft.sign(signer, append=True)


def review_root(draft: Metadata[Root], current: Root | None, *, now: datetime) -> None:
    """发布前的审查：版本号正好加 1，没过期，同时满足旧 root 和自己的门限。"""
    root = draft.signed
    expected = 1 if current is None else current.version + 1
    if root.version != expected:
        raise RootRejectedError(f"版本号要是 {expected}，这一份是 {root.version}")
    if root.is_expired(now):
        raise RootRejectedError("这份 root 已经过期")
    review_roles(root)
    if current is not None and (missing := missing_signatures(draft, current)):
        raise RootRejectedError(f"现在的 root 要求的签名还差 {missing} 个")
    if missing := missing_signatures(draft, root):
        raise RootRejectedError(f"这份 root 自己要求的签名还差 {missing} 个")
