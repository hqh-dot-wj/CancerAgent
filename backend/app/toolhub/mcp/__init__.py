"""MCP 客户端（docs/design/toolhub-v1.md 第 4 节，归 B1）。

传输、连接池、取操作列表、结果转换、错误映射。
执行侧（B2）只经 contracts.py 的 McpCaller 调它。
"""
