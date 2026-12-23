"""断网的机器上跑的命令：不用配数据库，出错说得清楚，不打印密钥（docs/design/store-v1.md 5.5）。"""

from __future__ import annotations

import getpass
import re
from pathlib import Path

import pytest
from tuf.api.metadata import Metadata, Root, Snapshot

from app.cli import main
from app.enums import TufRole
from app.tuf.ceremony import missing_signatures, online_key, role_key_ids
from app.tuf.commands import read_root
from app.tuf.keys import write_dev_keys

pytestmark = pytest.mark.unit

PASSPHRASE = "test-secret-value-01"
ONLINE = ("targets", "snapshot", "timestamp")


@pytest.fixture(autouse=True)
def _offline_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """没有数据库地址，也没有会话密钥；当前目录里没有 .env。"""
    monkeypatch.chdir(tmp_path)
    for name in ("STORE_DATABASE_URL", "STORE_SESSION_SECRET_KEY", "STORE_APP_ENV"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STORE_TUF_KEY_PASSPHRASE", PASSPHRASE)


@pytest.fixture
def keys(tmp_path: Path) -> Path:
    write_dev_keys(tmp_path / "keys", PASSPHRASE)
    return tmp_path / "keys"


def _run(*args: str | Path) -> int:
    return main(["tuf", *(str(arg) for arg in args)])


def _init(keys: Path, out: Path) -> Metadata[Root]:
    offline = [f"--root-key={keys / f'root-{number}.pub.pem'}" for number in (1, 2, 3)]
    online = [f"--{role}={keys / f'{role}.pub.pem'}" for role in ONLINE]
    assert _run("root", "init", *offline, *online, "--out", out) == 0
    return read_root(out)


def _sign(root: Path, key: Path, *previous: str | Path) -> int:
    return _run("root", "sign", root, "--key", key, *previous)


def test_sign_reports_how_many_are_missing(
    keys: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "1.root.json"
    _init(keys, root)
    outputs = []
    for name in ("root-1", "root-1", "root-3"):
        capsys.readouterr()
        assert _sign(root, keys / f"{name}.pem") == 0
        outputs.append(capsys.readouterr().out.splitlines()[-1])
    assert outputs == [
        "这一版 root 要求的签名还差 1 个",
        "这一版 root 要求的签名还差 1 个",
        "这一版 root 要求的签名够了",
    ]


def test_replacing_offline_keys_needs_both_generations(
    keys: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """换掉两把离线密钥：旧的一套、新的一套分别数，都够了才能发布。"""
    first, second = tmp_path / "1.root.json", tmp_path / "2.root.json"
    _init(keys, first)
    write_dev_keys(tmp_path / "new", PASSPHRASE)
    replacements = [keys / "root-1.pub.pem"]
    replacements += [tmp_path / "new" / f"root-{number}.pub.pem" for number in (2, 3)]
    offline = [f"--root-key={path}" for path in replacements]
    assert _run("root", "init", *offline, "--from", first, "--out", second) == 0
    draft = read_root(second).signed
    assert draft.version == 2
    for role in ONLINE:
        role_id = TufRole(role)
        assert role_key_ids(draft, role_id) == role_key_ids(read_root(first).signed, role_id)

    counts = []
    for key in (keys / "root-1.pem", keys / "root-2.pem", tmp_path / "new" / "root-2.pem"):
        capsys.readouterr()
        assert _sign(second, key, "--from", first) == 0
        counts.append(capsys.readouterr().out.splitlines()[1:])
    assert counts == [
        ["这一版 root 要求的签名还差 1 个", "上一版 root 要求的签名还差 1 个"],
        ["这一版 root 要求的签名还差 1 个", "上一版 root 要求的签名够了"],
        ["这一版 root 要求的签名够了", "上一版 root 要求的签名够了"],
    ]


def test_show(keys: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "1.root.json"
    root = _init(keys, path).signed
    _sign(path, keys / "root-2.pem")
    capsys.readouterr()
    assert _run("root", "show", path) == 0
    lines = capsys.readouterr().out.splitlines()
    one, two, three = role_key_ids(root, TufRole.ROOT)
    assert re.fullmatch(r"版本 1，\d{4}-\d\d-\d\d \d\d:\d\d UTC 过期", lines[0])
    assert lines[1:6] == [
        "有效签名 1 个，还不够",
        "root：门限 2",
        f"  {one}",
        f"  {two}  已签名",
        f"  {three}",
    ]
    assert lines[6:] == [
        line
        for role in ONLINE
        for line in (f"{role}：门限 1", f"  {role_key_ids(root, TufRole(role))[0]}")
    ]


@pytest.mark.security
def test_show_warns_about_a_tampered_draft(
    keys: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """公钥换了、keyid 没换：下面列的 keyid 看着都对，要先说清楚这份不能用，也不给签。"""
    path = tmp_path / "1.root.json"
    draft = _init(keys, path)
    write_dev_keys(tmp_path / "other", PASSPHRASE)
    replacement = (tmp_path / "other" / "targets.pub.pem").read_text("ascii")
    online_key(draft.signed, TufRole.TARGETS).keyval["public"] = replacement
    path.write_bytes(draft.to_bytes())
    capsys.readouterr()

    assert _run("root", "show", path) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == "不合规：keyid 和公钥的内容对不上"
    assert f"  {role_key_ids(draft.signed, TufRole.TARGETS)[0]}" in lines
    assert _sign(path, keys / "root-1.pem") == 1
    assert "keyid 和公钥的内容对不上" in capsys.readouterr().err
    assert path.read_bytes() == draft.to_bytes()


def test_passphrase_is_asked_for_when_not_configured(
    keys: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "1.root.json"
    _init(keys, root)
    monkeypatch.delenv("STORE_TUF_KEY_PASSPHRASE")
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return PASSPHRASE

    monkeypatch.setattr(getpass, "getpass", answer)
    assert _sign(root, keys / "root-1.pem") == 0
    assert prompts == ["离线密钥的口令："]
    assert missing_signatures(read_root(root), read_root(root).signed) == 1


@pytest.mark.parametrize("answer", ["", EOFError()], ids=["empty", "no-terminal"])
def test_no_passphrase_given(
    keys: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str | Exception,
) -> None:
    root = tmp_path / "1.root.json"
    _init(keys, root)
    monkeypatch.delenv("STORE_TUF_KEY_PASSPHRASE")

    def respond(_prompt: str) -> str:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(getpass, "getpass", respond)
    assert _sign(root, keys / "root-1.pem") == 1
    assert capsys.readouterr().err == "操作失败：没有给口令\n"


def test_failures_leave_the_draft_alone(
    keys: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "1.root.json"
    _init(keys, root)
    before = root.read_bytes()
    write_dev_keys(tmp_path / "other", PASSPHRASE)
    garbage = tmp_path / "garbage.json"
    garbage.write_text("{}", encoding="utf-8")
    cases: list[tuple[list[str | Path], str]] = [
        (["root", "sign", root, "--key", tmp_path / "other" / "root-1.pem"], "不是 root 角色的"),
        (["root", "sign", root, "--key", keys / "targets.pem"], "没有加密"),
        (["root", "sign", garbage, "--key", keys / "root-1.pem"], "不是 TUF 元数据"),
        (["root", "show", tmp_path / "missing.json"], "读不了"),
        (["root", "init", "--from", root, "--out", root], "已经存在，不覆盖"),
        (
            ["online", "rotate", "--role=targets", "--from", root, "--out", tmp_path / "2.json"]
            + ["--signer", keys / "targets.pub.pem"],
            "现在用的就是这把密钥",
        ),
        (["dev-keys", "--out", keys], "不覆盖"),
    ]
    for args, reason in cases:
        capsys.readouterr()
        assert _run(*args) == 1
        out, err = capsys.readouterr()
        assert (out, err.startswith("操作失败："), reason in err) == ("", True, True), err

    monkeypatch.setenv("STORE_TUF_KEY_PASSPHRASE", "test-secret-value-02")
    assert _sign(root, keys / "root-1.pem") == 1
    assert "口令不对" in capsys.readouterr().err
    assert root.read_bytes() == before
    assert not (tmp_path / "2.json").exists()


def test_other_metadata_is_not_taken_for_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "snapshot.json"
    path.write_bytes(Metadata(Snapshot()).to_bytes())
    assert _run("root", "show", path) == 1
    assert "不是 root 元数据" in capsys.readouterr().err


@pytest.mark.security
@pytest.mark.parametrize("app_env", ["staging", "prod"])
def test_dev_keys_only_in_development(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    app_env: str,
) -> None:
    monkeypatch.setenv("STORE_APP_ENV", app_env)
    assert _run("dev-keys", "--out", tmp_path / "keys") == 1
    assert "只能用于开发环境" in capsys.readouterr().err
    assert not (tmp_path / "keys").exists()


@pytest.mark.security
def test_nothing_secret_is_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    keys, root = tmp_path / "keys", tmp_path / "1.root.json"
    assert _run("dev-keys", "--out", keys) == 0
    printed = capsys.readouterr().out
    assert [line.partition("=")[0] for line in printed.splitlines()[1:]] == [
        "STORE_TUF_TARGETS_SIGNER",
        "STORE_TUF_SNAPSHOT_SIGNER",
        "STORE_TUF_TIMESTAMP_SIGNER",
    ]
    _init(keys, root)
    _sign(root, keys / "root-1.pem")
    _run("root", "show", root)
    captured = capsys.readouterr()
    everything = printed + captured.out + captured.err + caplog.text
    assert PASSPHRASE not in everything
    assert "PRIVATE KEY" not in everything
    secrets = [line for name in ("root-1", "targets") for line in _key_lines(keys / f"{name}.pem")]
    assert not [line for line in secrets if line in everything]


def _key_lines(path: Path) -> list[str]:
    return [line for line in path.read_text("ascii").splitlines() if not line.startswith("-")]
