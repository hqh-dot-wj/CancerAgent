"""签名索引的错误。说明会写进任务的 last_error、命令的输出，不带私钥和口令。"""

from __future__ import annotations


class TufError(Exception):
    """签名索引的错误，说明直接给运维看。"""


class RootMissingError(TufError):
    """还没有发布过 root，什么都签不了。"""

    def __init__(self) -> None:
        super().__init__("还没有 root，先做 root 仪式，再用 store-cli tuf root publish 发布")


class SignerError(TufError):
    """签名器没配、配错、缺客户端库，或者和 root 里的公钥对不上。"""


class KeyFileError(TufError):
    """密钥文件读不了、口令不对，或者不是 ECDSA P-256。"""


class RootRejectedError(TufError):
    """root 草稿不合规，或者不能发布。"""


class RootUnfinishedError(TufError):
    """换密钥的 root publish 停在了最后一步：公开桶里已经是新密钥签的，库里记着的还是旧 root。"""

    def __init__(self) -> None:
        super().__init__(
            "上一次 root publish 没有做完，用同一份 root 再执行一次 store-cli tuf root publish"
        )


class ReleaseIncompleteError(TufError):
    """有几个版本的制品有问题，没有上架；其余的变动已经发布了。"""


class MetadataCorruptError(TufError):
    """库里存的元数据通不过 root 的校验，不能拿它接着签。"""
