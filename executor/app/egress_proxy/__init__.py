"""沙箱出口代理（docs/design/executor-v1.md 6.2）：独立进程，python -m app.egress_proxy。

以 egress 用户运行，和 executor 的进程分开；只导入本包和标准库，不导入 app 里的别的模块。
和 executor 之间的约定在 protocol.py。
"""
