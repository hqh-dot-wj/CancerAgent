"""toolhub 的仓储，只本模块用（docs/design/toolhub-v1.md 第 13 节）。

按归属分文件，免得几组改同一个文件：
- tools.py：工具；同步和注册写操作的上游定义（B1）；
- operations.py：操作的列表、复核、改副作用（B3）；
- bindings.py：绑定、绑定的操作、HTTP 凭据（B3）；
- egress.py：出网白名单（B3）；
- execution.py：调用时的只读查询，以及把工具标成要重新同步（B2）。
"""
