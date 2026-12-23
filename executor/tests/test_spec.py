"""5.2 的容器参数和池键。"""

from __future__ import annotations

from app.config import ExecutorSettings
from app.sandbox.driver import MANAGED_LABEL, POOL_LABEL, managed_labels
from app.sandbox.spec import PoolKey, container_config, runtime_for, workspace_tmpfs
from runner.protocol import MIB, WORKSPACE_MAX_BYTES, WORKSPACE_MAX_FILES

LABELS = managed_labels({"agentplatform.test": "unit"})
PAGE_BYTES = 4096


def _config(*, egress: bool = False, runtime: str = "runsc") -> dict[str, object]:
    key = PoolKey(image="sha256:abc", runtime=runtime, egress=egress, tier_mb=512)
    return container_config(
        key, workspace_mb=64, egress_socket="/run/x/sandbox.sock", labels=LABELS
    )


def test_runtime_and_pool_names() -> None:
    assert runtime_for("runsc", egress=False) == "runsc"
    assert runtime_for("runsc", egress=True) == "runsc-egress"
    assert runtime_for("runc", egress=False) == "runc"
    assert runtime_for("runc", egress=True) == "runc"
    assert PoolKey("i", "runsc", False, 256).name == "runsc/256"
    assert PoolKey("i", "runsc-egress", True, 256).name == "runsc-egress/256"
    assert PoolKey("i", "runc", False, 512).name == "runc/512"
    assert PoolKey("i", "runc", True, 512).name == "runc-egress/512"


def test_workspace_tmpfs_options() -> None:
    assert workspace_tmpfs(64) == ("rw,size=64m,noexec,nosuid,nodev,uid=65534,gid=65534,mode=0700")


def test_default_workspace_holds_everything_within_the_limits() -> None:
    """合计没超过上限的工作区，下一次一定放得回去：tmpfs 按页记账，每个文件最多多占不到一页。"""
    size = ExecutorSettings(_env_file=None).workspace_mb * MIB
    rounded = WORKSPACE_MAX_BYTES + WORKSPACE_MAX_FILES * PAGE_BYTES
    assert size >= rounded + MIB  # 另外留一点给脚本自己的临时文件


def test_container_config_follows_5_2() -> None:
    config = _config()
    assert config["Image"] == "sha256:abc"
    assert config["User"] == "65534:65534"
    assert "Entrypoint" not in config
    assert "Cmd" not in config
    assert config["Labels"] == {
        MANAGED_LABEL: "1",
        "agentplatform.test": "unit",
        POOL_LABEL: "runsc/512",
    }
    assert config["OpenStdin"] is True
    assert config["StdinOnce"] is True
    assert config["Tty"] is False
    assert config["AttachStdout"] is False
    host = config["HostConfig"]
    assert isinstance(host, dict)
    assert host["Runtime"] == "runsc"
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["Tmpfs"] == {"/workspace": workspace_tmpfs(64), "/pkg": workspace_tmpfs(40)}
    assert host["Memory"] == host["MemorySwap"] == 512 * 1024 * 1024
    assert host["NanoCpus"] == 1_000_000_000
    assert host["PidsLimit"] == 64
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["Privileged"] is False
    assert host["AutoRemove"] is False
    assert host["LogConfig"] == {"Type": "none", "Config": {}}
    assert "Binds" not in host


def test_egress_pool_mounts_only_the_proxy_socket_read_only() -> None:
    host = _config(egress=True, runtime="runsc-egress")["HostConfig"]
    assert isinstance(host, dict)
    assert host["Binds"] == ["/run/x/sandbox.sock:/run/egress.sock:ro"]
    assert host["NetworkMode"] == "none"


def test_env_has_no_tenant_data() -> None:
    assert _config()["Env"] == [
        "HOME=/workspace",
        "TMPDIR=/workspace/tmp",
        "PYTHONDONTWRITEBYTECODE=1",
    ]
