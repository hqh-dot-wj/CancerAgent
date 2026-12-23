"""root 草稿、签名和审查的规则（docs/design/store-v1.md 5.1、5.5）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from securesystemslib.signer import CryptoSigner, Key, SSlibKey
from tuf.api.metadata import Metadata, Root

from app.enums import TufRole
from app.tuf.ceremony import (
    missing_signatures,
    new_root,
    next_root,
    online_key,
    review_root,
    role_key_ids,
    sign_root,
)
from app.tuf.errors import RootRejectedError
from tests.support.fakes import MemorySigners
from tests.support.signing import OfflineKeys

pytestmark = pytest.mark.unit

NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(days=365)


@pytest.fixture
def offline() -> OfflineKeys:
    return OfflineKeys()


@pytest.fixture
def online() -> dict[TufRole, Key]:
    return MemorySigners().public_keys()


@pytest.fixture
def first(offline: OfflineKeys, online: dict[TufRole, Key]) -> Metadata[Root]:
    return offline.sign(new_root(offline.public(), online, expires=EXPIRES))


def test_first_root(offline: OfflineKeys, online: dict[TufRole, Key]) -> None:
    root = new_root(offline.public(), online, expires=EXPIRES).signed
    assert (root.version, root.expires, root.consistent_snapshot) == (1, EXPIRES, True)
    assert root.get_delegated_role("root").threshold == 2
    assert role_key_ids(root, TufRole.ROOT) == [key.keyid for key in offline.public()]
    for role, key in online.items():
        assert role_key_ids(root, role) == [key.keyid]
        assert root.get_delegated_role(role.value).threshold == 1


def test_wrong_keys_are_refused(offline: OfflineKeys, online: dict[TufRole, Key]) -> None:
    one, two, three = offline.public()
    rsa = CryptoSigner.generate_rsa().public_key
    without_targets = {role: key for role, key in online.items() if role is not TufRole.TARGETS}
    cases = [
        ([one, two], online, "要有 3 把不同的离线密钥"),
        ([one, two, two], online, "要有 3 把不同的离线密钥"),
        ([one, two, rsa], online, "只能是 ECDSA P-256"),
        ([one, two, three], without_targets, "还要给出 targets 的密钥"),
        ([one, two, three], online | {TufRole.TIMESTAMP: one}, "一把密钥只能给一个角色用"),
        (
            [one, two, three],
            online | {TufRole.TIMESTAMP: online[TufRole.SNAPSHOT]},
            "一把密钥只能给一个角色用",
        ),
    ]
    for root_keys, online_keys, reason in cases:
        with pytest.raises(RootRejectedError, match=reason):
            new_root(root_keys, online_keys, expires=EXPIRES)


def test_renewal_changes_only_version_and_expiry(first: Metadata[Root]) -> None:
    later = EXPIRES + timedelta(days=300)
    renewed = next_root(first.signed, [], {}, expires=later)
    assert (renewed.signed.version, renewed.signed.expires) == (2, later)
    assert renewed.signatures == {}
    assert renewed.signed.keys == first.signed.keys
    assert renewed.signed.roles == first.signed.roles


def test_next_root_does_not_touch_the_current_one(first: Metadata[Root]) -> None:
    before = first.to_bytes()
    replacements = MemorySigners().public_keys()
    changed = next_root(first.signed, OfflineKeys().public(), replacements, expires=EXPIRES)
    assert online_key(changed.signed, TufRole.TARGETS) == replacements[TufRole.TARGETS]
    assert first.to_bytes() == before


def test_replaced_keys_leave_the_root(first: Metadata[Root]) -> None:
    old = online_key(first.signed, TufRole.SNAPSHOT)
    new = CryptoSigner.generate_ecdsa().public_key
    changed = next_root(first.signed, [], {TufRole.SNAPSHOT: new}, expires=EXPIRES).signed
    assert old.keyid not in changed.keys
    assert role_key_ids(changed, TufRole.SNAPSHOT) == [new.keyid]


def test_signatures_count_once_per_key(offline: OfflineKeys, online: dict[TufRole, Key]) -> None:
    draft = new_root(offline.public(), online, expires=EXPIRES)
    remaining = []
    for signer in (offline.signers[0], offline.signers[0], offline.signers[2]):
        sign_root(draft, signer, None)
        remaining.append(missing_signatures(draft, draft.signed))
    assert remaining == [1, 1, 0]


def test_only_root_keys_can_sign(offline: OfflineKeys, first: Metadata[Root]) -> None:
    """换掉的旧密钥只在上一版里：给出上一版才认得它。"""
    draft = next_root(first.signed, OfflineKeys().public(), {}, expires=EXPIRES)
    with pytest.raises(RootRejectedError, match="不是 root 角色的"):
        sign_root(draft, CryptoSigner.generate_ecdsa(), first.signed)
    with pytest.raises(RootRejectedError, match="用 --from 给出上一版"):
        sign_root(draft, offline.signers[0], None)
    sign_root(draft, offline.signers[0], first.signed)
    assert missing_signatures(draft, first.signed) == 1
    assert missing_signatures(draft, draft.signed) == 2


def test_previous_root_must_be_the_one_before(offline: OfflineKeys, first: Metadata[Root]) -> None:
    third = next_root(
        next_root(first.signed, [], {}, expires=EXPIRES).signed, [], {}, expires=EXPIRES
    )
    with pytest.raises(RootRejectedError, match="--from 要给第 2 版 root"):
        sign_root(third, offline.signers[0], first.signed)


def _lower_threshold(root: Root) -> None:
    root.get_delegated_role("root").threshold = 1


def _second_online_key(root: Root) -> None:
    root.add_key(CryptoSigner.generate_ecdsa().public_key, "targets")


def _no_consistent_snapshot(root: Root) -> None:
    root.consistent_snapshot = False


def _same_key_twice(root: Root) -> None:
    """第一把离线密钥换个 keyid 再列一次，顶掉第三把：一个人签两遍就够门限了。"""
    first, _, third = role_key_ids(root, TufRole.ROOT)
    key = root.get_key(first)
    root.revoke_key(third, "root")
    root.add_key(SSlibKey("f" * 64, key.keytype, key.scheme, dict(key.keyval)), "root")


def _swapped_content(root: Root) -> None:
    """keyid 不变，公钥换成另一把：只核对 keyid 的人看不出来。"""
    other = CryptoSigner.generate_ecdsa().public_key
    online_key(root, TufRole.TARGETS).keyval["public"] = other.keyval["public"]


def _broken_content(root: Root) -> None:
    online_key(root, TufRole.SNAPSHOT).keyval["public"] = "not a public key"


def _unlisted_key(root: Root) -> None:
    del root.keys[role_key_ids(root, TufRole.TIMESTAMP)[0]]


KEY_ID_MISMATCH = "keyid 和公钥的内容对不上"


@pytest.mark.security
@pytest.mark.parametrize(
    ("weaken", "reason"),
    [
        (_lower_threshold, "门限 2"),
        (_second_online_key, "targets 要有一把在线密钥"),
        (_no_consistent_snapshot, "consistent_snapshot"),
        (_same_key_twice, KEY_ID_MISMATCH),
        (_swapped_content, KEY_ID_MISMATCH),
        (_broken_content, KEY_ID_MISMATCH),
        (_unlisted_key, KEY_ID_MISMATCH),
    ],
)
def test_hand_edited_root_is_refused(
    offline: OfflineKeys,
    first: Metadata[Root],
    weaken: Callable[[Root], None],
    reason: str,
) -> None:
    """绕过 root init 手写的 root，签名再齐也不发布。"""
    draft = next_root(first.signed, [], {}, expires=EXPIRES)
    weaken(draft.signed)
    offline.sign(draft, count=3)
    with pytest.raises(RootRejectedError, match=reason):
        review_root(draft, first.signed, now=NOW)


@pytest.mark.security
def test_tampered_draft_is_not_signed(offline: OfflineKeys, first: Metadata[Root]) -> None:
    """离线的机器上就拦下来，不等到发布。"""
    draft = next_root(first.signed, [], {}, expires=EXPIRES)
    _swapped_content(draft.signed)
    with pytest.raises(RootRejectedError, match=KEY_ID_MISMATCH):
        sign_root(draft, offline.signers[0], first.signed)
    assert draft.signatures == {}


def test_good_root_passes_the_review(offline: OfflineKeys, first: Metadata[Root]) -> None:
    review_root(first, None, now=NOW)
    second = offline.sign(next_root(first.signed, [], {}, expires=EXPIRES))
    review_root(second, first.signed, now=NOW)
    with pytest.raises(RootRejectedError, match="版本号要是 1"):
        review_root(second, None, now=NOW)
