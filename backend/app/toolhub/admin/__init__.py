"""工具中心的后台业务（docs/design/toolhub-v1.md 第 13 节），只给本模块的 api 用。

用请求的会话，不经过 ToolhubService。
- 工具：tools_service.py（注册、修改、启停、删除、引用）、tools_connect.py（连接测试、换连接）、
  tools_changes.py、tools_views.py，同步在 sync.py、sync_runner.py；
- 操作与复核：review.py，操作定义转成接口字段在 operation_views.py；
- 绑定：bindings_service.py、binding_rules.py（能不能调用、绑定凭据）、function_names.py；
- HTTP 凭据与目标检查：http_credentials_service.py；出网白名单：egress_service.py；
- 共用：context.py（请求上下文、工作单元、审计与 outbox、幂等新建）。
"""
