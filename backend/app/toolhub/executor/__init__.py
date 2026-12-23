"""平台连 executor 的客户端（docs/design/executor-v1.md 第 8 节）。

client.py 发请求，errors.py 是错误码。toolhub 内部用：代码节点经 execution/code_calls.py 调用，
runtime 只经 service.py 的 run_code。
"""
