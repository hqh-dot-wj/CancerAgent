"""仓库、安装包接口的错误（docs/design/store-v1.md 6.4、7.2–7.7）。通用的在 errors.py。

说明（detail）里只放包 ID、版本、域名这类公开的信息，不放仓库的完整地址和内部细节。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from http import HTTPStatus

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, not_found
from app.toolhub.enums import InstallBlock

# PACKAGE_INVALID 的 issues 最多带这么多处
PACKAGE_ISSUES_MAX = 20

BLOCK_TITLES: Mapping[InstallBlock, str] = {
    InstallBlock.STORE_INDEX_STALE: "仓库目录已过期，同步成功后才能安装",
    InstallBlock.PACKAGE_NOT_INSTALLABLE: "这个版本不能安装",
    InstallBlock.PACKAGE_TOO_NEW: "这个版本刚发布，还没到允许安装的时间",
    InstallBlock.PACKAGE_ALREADY_INSTALLED: "这个包已经安装过了",
    InstallBlock.PACKAGE_INCOMPATIBLE: "这个版本和当前平台不兼容",
    InstallBlock.PACKAGE_RUNTIME_UNAVAILABLE: "运行环境缺少这个版本要的库",
    InstallBlock.PACKAGE_ISOLATION_UNAVAILABLE: "风险等级 L3 的包需要更强的隔离，现在不能安装",
}


# ---------------------------------------------------------------- 404


def store_not_enabled() -> AppError:
    return not_found(code="STORE_NOT_ENABLED", title="没有启用仓库")


def store_package_not_found() -> AppError:
    return not_found(code="STORE_PACKAGE_NOT_FOUND", title="仓库里没有这个包")


def store_version_not_found() -> AppError:
    """没有这个版本，或者已经吊销。"""
    return not_found(code="STORE_VERSION_NOT_FOUND", title="仓库里没有这个版本")


def package_version_not_found() -> AppError:
    """没装过这个版本，或者超出保留数已经清理。"""
    return not_found(code="PACKAGE_VERSION_NOT_FOUND", title="没有保留这个版本")


def package_file_not_found() -> AppError:
    """没有 README、图标，或者技能目录里没有这个文件。"""
    return not_found(code="PACKAGE_FILE_NOT_FOUND", title="没有这个文件")


# ---------------------------------------------------------------- 400


def package_timeout_exceeded(seconds: int) -> AppError:
    """改工具的超时：超过了包的清单里写的上限。"""
    return bad_request("PACKAGE_TIMEOUT_EXCEEDED", "超时不能超过包规定的上限", f"最多 {seconds} 秒")


# ---------------------------------------------------------------- 409


def install_blocked(block: InstallBlock, detail: str | None = None) -> AppError:
    """7.2 第 2 步的检查没过。"""
    return conflict(block.value, BLOCK_TITLES[block], detail)


def package_verification_failed(detail: str | None = None) -> AppError:
    """下载的制品和签名索引里的长度、sha256 对不上。"""
    return conflict("PACKAGE_VERIFICATION_FAILED", "包没有通过校验", detail)


def package_manifest_mismatch(detail: str) -> AppError:
    """清单的 id、version、type，或者平台按制品算出的风险等级、权限，和目录里登记的不一样。"""
    return conflict("PACKAGE_MANIFEST_MISMATCH", "包的清单和仓库目录不一致", detail)


def permissions_changed() -> AppError:
    """管理员确认的那份权限，和目录里的（切换时是装的时候存下的）不一样。"""
    return conflict("PERMISSIONS_CHANGED", "权限有变化，请重新确认")


def package_invalid(issues: Iterable[Mapping[str, str]]) -> AppError:
    """签过名的制品没过平台自己的解包检查；issues 每项 {code, path, message}。"""
    shown = [dict(item) for item in issues][:PACKAGE_ISSUES_MAX]
    return AppError(
        status_code=HTTPStatus.CONFLICT,
        code="PACKAGE_INVALID",
        title="包不合规",
        detail=shown[0]["message"] if shown else None,
        extensions={"issues": shown},
    )


def package_version_not_newer(current: str) -> AppError:
    return conflict("PACKAGE_VERSION_NOT_NEWER", "只能升级到更高的版本", f"当前版本是 {current}")


def package_version_revoked() -> AppError:
    """切换到已吊销的版本。"""
    return conflict("PACKAGE_VERSION_REVOKED", "这个版本已被吊销，不能切换过去")


def package_secrets_unreadable(detail: str | None = None) -> AppError:
    """升级、切换要删掉新版本没有的密钥项，存着的却解不开：主密钥没配全，或者密文坏了。"""
    return conflict("PACKAGE_SECRETS_UNREADABLE", "密钥配置无法解密，请先重新填写", detail)


# ---------------------------------------------------------------- 5xx


def store_unreachable() -> AppError:
    """下载制品、README、图标时连不上仓库。"""
    return AppError(
        status_code=HTTPStatus.BAD_GATEWAY,
        code="STORE_UNREACHABLE",
        title="连不上仓库",
    )


def store_sync_unavailable() -> AppError:
    """「立即同步」没有投递出去：消息队列连不上。定时的同步恢复后照常跑。"""
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="STORE_SYNC_UNAVAILABLE",
        title="没能发起同步，请稍后再试",
    )


def package_archive_unavailable() -> AppError:
    """平台自己存的制品读不出来，或者和安装时记下的 sha256 不一样。"""
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="PACKAGE_ARCHIVE_UNAVAILABLE",
        title="读不到已安装的包",
    )


def package_archive_not_saved() -> AppError:
    """安装、升级时没能写进对象存储，什么都没装上。"""
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="PACKAGE_ARCHIVE_NOT_SAVED",
        title="没能保存这个包，请稍后再试",
    )
