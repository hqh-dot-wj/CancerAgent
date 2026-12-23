# 工具执行服务、代码节点与函数工具 v1（M3）

> 状态：已定。第 15 节的待确认项都按推荐定下（2026-12-23），按第 1 节分两期实现。M3.1、M3.2 都已实现，实现时定下的细节分别见第 17、18 节。
> 依据：`docs/architecture.md` 第 11.1–11.3 节、12.1、ADR-10、ADR-18；`docs/design/toolhub-v1.md`；`docs/design/agent-v1.md` 第 3.5 节。调研的来源列在附录 A。
> 范围：
> - executor 本身：沙箱、预热池、运行器、出网、脱敏；
> - 平台侧的 executor 客户端；
> - 工作流的代码节点；
> - 函数工具：在后台编写、试运行、发布，绑给智能体调用。
>
> 不在本文：仓库、函数包和技能包，它们给 executor 加的东西见 `docs/design/store-v1.md` 第 8 节（M4）；按包构建依赖镜像、microVM 沙箱（推后，见 store-v1.md 第 16 节）；代码节点联网；按用户的 OAuth。

## 0 已定决策

下表是本文的做法。第 15 节列了当时的备选和取舍。

| 问题 | 决定 |
| --- | --- |
| 隔离边界 | 每次执行一个新的 gVisor（runsc）容器，用完即删。容器、沙箱内核、`/workspace`、进程都不跨执行复用；同一个容器里不串行跑第二段代码。技能要跨脚本保留文件，靠平台随请求带进带出的工作区快照，不靠复用容器（store-v1.md 10.1） |
| 做不到就拒绝 | runsc 不可用、要求的隔离级别做不到、出网授权登记失败、资源限额设不上，一律拒绝执行。不退回 runc，也不退回直连 |
| 容器管理 | executor 经 Docker Engine API 管理容器，客户端用 aiodocker。daemon.json 注册两个运行时：`runsc`（断网）、`runsc-egress`（断网，只能连挂进来的 Unix socket） |
| 运行器 | 镜像里只读的运行器作 1 号进程，用户代码在它起的子进程里跑。结果走单独的文件描述符，不和用户的 stdout 混在一起 |
| 代码节点 | 只支持 Python 3.13。入口是 `def main(<声明的输入>) -> dict`，也可以是 `async def`。断网，只能用镜像里预装的库，输出由平台按声明的类型校验 |
| 函数工具 | 在后台编写，代码存在平台库里，执行时随请求下发。草稿和不可变的版本分开，发布就是复核。所有绑定都用当前版本 |
| 出网 | 只有函数工具能声明域名，只放公网域名、只放 443 端口。流量经沙箱专用的出口代理，代理按本次执行的令牌放行 |
| 密钥 | 不进容器配置，随请求交给运行器，只设进用户代码子进程的环境。executor 返回前脱敏一道，平台落库前再脱敏一道 |
| 平台与 executor 之间 | mTLS，消息用 protobuf。executor 不连任何业务数据库，不记请求体 |
| 平台进程 | 不 import、不 exec、也不解析用户代码。读签名、从类型注解生成 schema，都交给 executor |
| 高风险档 | M3 只有 gVisor 一档。要求 microVM 的请求返回 `ISOLATION_UNAVAILABLE`；用户代码不能起子进程 |

## 1 分期与验收

| 期 | 内容 | 验收 |
| --- | --- | --- |
| M3.1 | executor：沙箱、预热池、运行器、清理、mTLS；平台侧客户端；代码节点（后端、面板、调试） | 代码节点在对话型、任务型和单节点试跑里都能跑通。安全测试证明：沙箱读不到别的执行的文件，没有网络；超出内存、进程数、时长的执行被杀；executor 被强杀后重启，没有残留容器 |
| M3.2 | 沙箱出口代理与令牌；函数工具（表、编写、analyze、试运行、发布、回滚、绑定与调用）；两道脱敏 | 函数工具在后台写好、试运行、发布，绑给智能体后由模型调用。安全测试证明：沙箱只能经代理访问声明的公网域名，访问不到内网和元数据地址；密钥不出现在日志和执行详情里 |

架构文档第 18 章的 M3 一行拆成这两行（第 16 节）。

## 2 名词

| 名词 | 含义 |
| --- | --- |
| 一次执行 | executor 收到的一个请求：跑一次代码节点，调一次函数工具，或者分析一次函数工具的代码。对应一个沙箱容器 |
| 沙箱容器 | 用 runsc 起的容器，只用一次 |
| 运行器 | 镜像里的 `/opt/runner/runner.py`，容器的 1 号进程。读请求，起子进程跑用户代码，收结果 |
| 预热池 | 预先起好、在 stdin 上等请求的沙箱容器 |
| 资源档 | 一组内存、CPU、进程数的取值。创建容器时就定死，所以预热池按档分 |
| 沙箱出口代理 | 只给沙箱用的 CONNECT 代理。平台自己的流量仍走原来的 Smokescreen，两者是不同的实例 |
| 出网令牌 | 一次执行一个，代理凭它查这次执行能访问哪些域名 |
| 函数工具版本 | 函数工具发布出的一份不可变的代码和定义 |

## 3 executor 的部署与进程

- **主机**：独立主机，即架构文档第 6 节的执行区，只跑 Docker Engine、runsc、executor 和沙箱出口代理。能访问 `docker.sock` 就等于宿主 root，所以这台主机上不放别的服务。
- **进程**：两个进程都由 systemd 管。

  | 进程 | 用户 | 做什么 |
  | --- | --- | --- |
  | `api` | `executor`（在 docker 组） | uvicorn 加 FastAPI，接平台的请求，管预热池，经 `docker.sock` 起停容器 |
  | `egress` | `egress`（不在 docker 组） | 沙箱出口代理（6.2），监听两个 Unix socket：沙箱用的 `sandbox.sock`，executor 登记授权用的 `control.sock` |

  `api` 的 `ExecStartPre` 按标签强删残留的沙箱容器（5.6）。
- **版本**：
  - runsc 钉一个发布日期，生产和 CI 用同一个；
  - 运行镜像由平台构建，按摘要引用（5.3）；
  - 启动时自检：`docker info` 里有 `runsc`、`runsc-egress` 两个运行时；`runsc --version` 不早于钉住的日期；镜像能按摘要拉到。生产和预发自检不过就拒绝启动，`/readyz` 返回自检结果。
- **daemon.json**（`deploy/gvisor/daemon.json.example` 改成这样）：

  ```json
  {
    "runtimes": {
      "runsc": {
        "path": "/usr/local/bin/runsc",
        "runtimeArgs": ["--platform=systrap", "--network=none"]
      },
      "runsc-egress": {
        "path": "/usr/local/bin/runsc",
        "runtimeArgs": ["--platform=systrap", "--network=none", "--host-uds=open"]
      }
    }
  }
  ```

  - runsc 的参数按运行时名全局生效，所以每种网络方式注册一个名字。
  - 不用 `--network=host`、`--allow-flag-override`、`--ignore-cgroups` 和任何 `TESTONLY-*` 参数；`--oci-seccomp`、`--net-raw` 保持默认。
- **内存**：宿主关掉 swap。tmpfs 计入容器的内存限额，`--memory-swap` 设成和 `--memory` 相等。
- **配置**：`executor/app/config.py`，前缀 `EXECUTOR_`。现有的 `high_risk_runtime`、`egress_proxy_url`、`max_pids` 去掉，`max_timeout_seconds` 改成毫秒。

  | 设置 | 默认 | 说明 |
  | --- | --- | --- |
  | `SANDBOX_DRIVER` | `docker` | `docker`；单元测试用 `fake` |
  | `SANDBOX_RUNTIME` | `runsc` | `runsc` 或 `runc`。`runc` 只在 `APP_ENV=dev` 时允许，见第 12 节 |
  | `RUNTIME_IMAGE` | — | 运行镜像。生产和预发必须写成 `…@sha256:…` |
  | `MEMORY_TIERS_MB` | `256,512,1024` | 资源档 |
  | `WARM_POOL_SIZE` | `2` | 每个池保持的空闲容器数 |
  | `MAX_CONCURRENCY` | `16` | 同时在跑的执行数 |
  | `QUEUE_WAIT_MS` | `2000` | 排队最多等多久，等不到返回 `SANDBOX_BUSY` |
  | `MAX_LARGE_BODIES` | `4` | 同时占着内存的大请求数：超过 1 MiB、带包或工作区的，从开始读算到写进沙箱（M4） |
  | `MAX_TIMEOUT_MS` | `300000` | 单次执行的上限 |
  | `WORKSPACE_MB` | `72` | `/workspace` 的大小。比工作区的上限（合计 64 MiB）多留 8 MiB：文件按页占空间，零碎文件多时，没超限的工作区也可能放不回去（M4） |
  | `EGRESS_SANDBOX_SOCKET` | `/run/agent-egress/sandbox.sock` | 挂进沙箱的代理 socket |
  | `EGRESS_CONTROL_SOCKET` | `/run/agent-egress/control.sock` | 登记和撤销出网授权 |
  | `REQUIRE_MTLS` | `true` | 只有 `APP_ENV=dev` 能关 |
  | `TLS_CERT_FILE`、`TLS_KEY_FILE`、`TLS_CLIENT_CA_FILE` | — | 开 mTLS 时三项都必填 |

- **mTLS**：uvicorn 自己终结 TLS，`ssl_cert_reqs` 设为 `CERT_REQUIRED`，`ssl_ca_certs` 只放签发平台客户端证书的 CA。开发环境关掉 mTLS 时走明文 HTTP，生产和预发不允许关。

## 4 接口

### 4.1 契约

`protos/executor/v1/executor.proto` 改成下面这样。现在还没有调用方，所以直接改 v1，不另开 v2。改完用 `make gen-proto`（即 `uv run --directory backend python ../scripts/gen_proto.py`）生成到 backend 和 executor。

```proto
enum ExecutionKind {
  EXECUTION_KIND_UNSPECIFIED = 0;
  EXECUTION_KIND_CODE = 1;      // 代码节点
  EXECUTION_KIND_FUNCTION = 2;  // 函数工具的调用和试运行
  EXECUTION_KIND_ANALYZE = 3;   // 读函数工具的签名，生成 schema 草稿
  EXECUTION_KIND_SCRIPT = 4;    // 技能脚本（M4）
}

enum Isolation {
  ISOLATION_UNSPECIFIED = 0;
  ISOLATION_SANDBOX = 1;   // gVisor
  ISOLATION_MICROVM = 2;   // 还没有，一律返回 ISOLATION_UNAVAILABLE
}

message ExecutionLimits {
  uint32 timeout_ms = 1;
  uint32 memory_mb = 2;    // 取不小于它的最小资源档
}

message ExecuteRequest {
  string request_id = 1;                 // 平台的幂等键；executor 只用来记日志，并传给 ctx
  string run_id = 2;                     // 只用于日志；试运行、分析时为空
  ExecutionKind kind = 3;
  Isolation isolation = 4;
  string source = 5;                     // 用户代码，UTF-8，上限 256 KiB
  string entry = 6;                      // 入口函数名，空时取 main
  bytes arguments_json = 7;              // 对象
  bytes config_json = 8;                 // 非密钥配置，对象；代码节点为空
  map<string, string> secrets = 9;       // 只设进子进程的环境，见第 7 节
  repeated string allowed_domains = 10;  // 为空就完全断网
  ExecutionLimits limits = 11;
  // 12–17 是包、脚本和运行环境的字段，见 store-v1.md 8.1（M4）
}

enum ExecutionStatus {
  EXECUTION_STATUS_UNSPECIFIED = 0;
  EXECUTION_STATUS_SUCCEEDED = 1;
  EXECUTION_STATUS_FAILED = 2;
}

message StreamPreview {
  string text = 1;          // 脱敏、截断后的文本
  bool truncated = 2;
  uint64 total_bytes = 3;   // 用户代码实际写出的字节数
}

message Parameter {
  string name = 1;
  bool keyword_only = 2;
  bool has_default = 3;
  bytes default_json = 4;   // 默认值能转成 JSON 时才有
  bytes schema_json = 5;    // 按类型注解推出的 schema，推不出来时为空
  string description = 6;   // docstring 里 Args 一段的说明
}

message Analysis {
  bool found = 1;           // 入口存在且可以调用
  bool is_async = 2;
  repeated Parameter parameters = 3;  // 不含 ctx
  bool takes_ctx = 4;       // 有仅关键字参数 ctx
  bool has_var_args = 5;    // 有 *args 或 **kwargs
  bool has_positional_only = 6;
  string summary = 7;       // docstring 的第一段
}

message ExecuteResponse {
  ExecutionStatus status = 1;
  bytes output_json = 2;       // 成功时是对象
  string error_code = 3;       // 见 5.7
  string error_message = 4;    // 脱敏后，最多 2000 个字符
  string error_traceback = 5;  // 只含用户代码的帧，脱敏后，最多 8 KiB
  StreamPreview stdout = 6;
  StreamPreview stderr = 7;
  uint64 duration_ms = 8;      // executor 自己量的
  Analysis analysis = 9;       // 只有 ANALYZE 才有
  // 11–13 是脚本的退出码、工作区和文件变化，见 store-v1.md 8.1（M4）
}
```

现有的 `ToolKind`、`RiskLevel`、`ExecuteToolRequest`、`ExecuteToolResponse` 删掉。风险分级（L0–L3）归平台和仓库管，executor 只看 `isolation`。

### 4.2 HTTP

| 方法与路径 | 说明 |
| --- | --- |
| `POST /v1/executions` | 请求体是 `ExecuteRequest`，`Content-Type: application/protobuf`，响应是 `ExecuteResponse`。执行失败也返回 200，原因写在 `error_code` 里。400、413、415、422 表示请求本身不对，503 表示 executor 没就绪 |
| `GET /v1/runtimes` | 有哪些运行环境，各装了哪些库（M4，store-v1.md 8.3） |
| `GET /livez`、`/healthz`、`/readyz` | 已有。`/readyz` 加上自检结果和各池的空闲数 |

- 请求体上限 1 MiB；带包、带工作区快照的最多 32 MiB，超过 1 MiB 的同时最多有 `MAX_LARGE_BODIES` 个占着内存（从开始读算到写进沙箱），30 秒没传完返回 408（M4，store-v1.md 8.1）。
- 平台断开连接时（运行被取消、整次运行超时），executor 杀掉这次执行的容器。
- JSON 只为调试保留，`transport.py` 已经能按 `Content-Type` 和 `Accept` 协商。平台一律发 protobuf。

### 4.3 请求校验

平台发来的请求也要做边界检查，不合格返回 422 `EXECUTION_REQUEST_INVALID`：

- `kind`、`isolation` 是已知的值；
- `source` 不为空、不超过 256 KiB，能按 UTF-8 解码；
- `entry` 是合法的 Python 标识符，不是关键字；
- `arguments_json`、`config_json` 是对象，嵌套不超过 32 层；
- `secrets` 的名字合规（第 7 节），值不含 NUL；
- `allowed_domains` 每项合规（6.3）；
- `limits` 不超过 `MAX_TIMEOUT_MS` 和最大的资源档；
- 带包、脚本、工作区的，另外的规则见 store-v1.md 8.1（M4）。

## 5 一次执行

### 5.1 流程

1. 校验请求（4.3）。按 `isolation` 选运行时，做不到就返回 `ISOLATION_UNAVAILABLE`。
2. 取一个执行名额。排队超过 `QUEUE_WAIT_MS` 就返回 `SANDBOX_BUSY`。
3. 有 `allowed_domains` 时，生成令牌，经 `control.sock` 登记授权（6.3）。登记失败返回 `SANDBOX_ERROR`。
4. 从池里取一个容器。池键是镜像、运行时名、资源档；池空了就同步冷启动一个。
5. attach 到容器的 stdin 和 stdout，先挂上 `wait`，再写一行请求（5.4）。协议不依赖 stdin 的 EOF，因为 aiodocker 不支持半关闭。
6. 按上限读 stdout 上的结果帧。到了截止时间加 3 秒还没读完，就 `docker kill`。
7. 等容器退出，inspect 取退出码和 `OOMKilled`，然后强删容器。
8. 撤销出网授权，关掉这次执行的在途隧道。
9. 用自己的时钟算耗时，脱敏（第 7 节），映射成 `ExecuteResponse`。
10. 在后台给池补一个容器。

不管哪一步出错，第 7、8 步都照做。

### 5.2 容器参数

```
--runtime=<runsc | runsc-egress>   --network none
--read-only   --tmpfs /workspace:size=72m,noexec,nosuid,nodev
--tmpfs /pkg:size=40m,noexec,nosuid,nodev   # 解包用（M4，store-v1.md 8.2）
--memory=<档>m   --memory-swap=<档>m   --cpus=1   --pids-limit=64
--cap-drop=ALL   --security-opt=no-new-privileges   --user 65534:65534
--log-driver none   -i（OpenStdin、StdinOnce），不开 TTY
-e HOME=/workspace   -e TMPDIR=/workspace/tmp   -e PYTHONDONTWRITEBYTECODE=1
--label agentplatform.managed=1   --label agentplatform.pool=<池键>
```

- `runsc-egress` 的容器另外把 `EGRESS_SANDBOX_SOCKET` 只读挂到 `/run/egress.sock`，不挂别的宿主路径。
- 创建参数里没有任何租户数据：不用 `-e` 传密钥和令牌，代码和参数也不在里面。
- 不加 `--init`。运行器是 1 号进程，自己回收子进程。
- 资源档：内存取不小于请求值的最小档，CPU 固定 1 核，进程数 64。
- 不开 `AutoRemove`：容器一退出就被删的话，拿不到 `OOMKilled`。执行结束后先 inspect 再删，崩溃残留靠清扫（5.6）。runsc 下 `OOMKilled` 是否如实报告，要实测（第 13 节）。

### 5.3 运行镜像

- `executor/images/python313/Dockerfile`：
  - 基于 `python:3.13-slim`，按摘要钉住；
  - 装预装的库（第 15 节第 9 项）；
  - 运行器是一个包，装在 `/opt/runner/runner/`，属主 root，只读。site-packages 里放一个 `.pth` 指向 `/opt/runner`，`python -I` 也找得到它；
  - 卸掉 pip，不带编译器；去掉 sh、dash、bash、rbash，Python 的 `subprocess` 不依赖它们。
- 由 CI 构建，推到内部镜像仓库；executor 按摘要拉取。开发机本地 `docker build`，`EXECUTOR_RUNTIME_IMAGE` 写标签。
- 构建的最后一步跑 `check_image.py`，不通过就构建失败。它检查：没有 setuid、setgid 文件和设备节点；没有 shell、pip、编译器；运行器只读；预装的库都能导入。2026 年 gVisor 的两起能拿到宿主 root 的逃逸，前提都是攻击者能控制镜像（附录 A）。

### 5.4 运行器

- **等请求**：容器起来后，运行器阻塞在读 stdin。读到请求之前不输出任何东西；最多等 10 分钟，到点自己退出，由池补一个新的。
- **请求**：一行 JSON，以 `\n` 结尾，最多读 1 MiB 加 1 个字节：

  ```json
  {"v": 1, "kind": "function", "source": "…", "entry": "main",
   "arguments": {"text": "hi"}, "config": {"region": "cn"},
   "idempotency_key": "…",
   "env": {"API_KEY": "…", "HTTPS_PROXY": "http://exec:…@127.0.0.1:3128"},
   "limits": {"timeout_ms": 30000, "memory_mb": 256, "output_bytes": 1048576,
              "stream_bytes": 65536, "stream_total_bytes": 8388608}}
  ```

  - `idempotency_key` 取 `ExecuteRequest.request_id`；
  - `env` 由 executor 组好，里面是密钥和代理变量（6.1）；
  - `limits` 里后三项是 executor 的固定值，不由平台传。
- **子进程**：
  - 运行器把 `source` 写进 `/workspace/main.py`，任务（入口、参数、配置等）写进内存里的匿名文件（memfd；没有时退回 `/workspace/tmp` 下一个已删除的临时文件），不占 `/workspace` 的额度，然后起子进程 `python -I -B -X int_max_str_digits=4300 -m runner.child <任务fd> <结果fd>`：
    - stdin 接 `/dev/null`，stdout、stderr 接到运行器读的管道；
    - 两个描述符用 `pass_fds` 传进去。子进程读完任务就关掉任务描述符，把结果通道挪到 fd 3；
    - `start_new_session=True`；
    - 环境里只有精简的基础变量，加上请求里的 `env`。运行器自己的环境里没有密钥。
  - 任务准备不了（写不下、描述符用完）时不起子进程，返回 `RESOURCE_LIMIT`，说明里写明代码没有运行。
  - 子进程依次做这几件事：
    1. 设 rlimit：AS 取内存档的 80%，CPU 取超时加 1 秒，FSIZE 取 `statvfs("/workspace")` 算出的实际大小（拿不到时取 64 MiB），NOFILE 256，NPROC 64，CORE 0；
    2. 设 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`；
    3. 装 seccomp 过滤，拒绝 `execve`、`execveat`（第 15 节第 11 项，要在 gVisor 下实测）；
    4. 按路径导入 `/workspace/main.py`；
    5. 取入口函数；`async def` 的用 `asyncio.run` 调；
    6. 把返回值序列化后写进 fd 3。
  - 运行器调 `prctl(PR_SET_DUMPABLE, 0)`。容器去掉了全部 capability，子进程打不开运行器的 fd。gVisor 下是否如此，要实测。
- **三种 kind**：
  - `code`：调 `main(**arguments)`。
  - `function`：调 `main(**arguments, ctx=ctx)`，签名里有仅关键字参数 `ctx` 时才传。`ctx.config` 是 `config`，`ctx.secret(name)` 读对应的环境变量（10.4），`ctx.idempotency_key` 是请求里的幂等键。
  - `analyze`：导入模块，读入口的签名和 docstring，按类型注解生成 schema 草稿（10.3），不调用入口。
- **返回值的检查**：子进程序列化时查一次，运行器再查一次。
  - 根必须是对象；
  - 用 `json.dumps(..., allow_nan=False)`；
  - 整数在 ±(2^53−1) 之内；
  - 字符串和键里不能有 `\u0000`，PostgreSQL 的 jsonb 存不下；
  - 嵌套不超过 32 层；
  - 序列化后不超过 1 MiB。
  - 超过大小是 `OUTPUT_TOO_LARGE`，其余不合格是 `OUTPUT_INVALID`。
- **stdout、stderr**：各留前 64 KiB。超出的部分照读、丢弃、计数；两者合计超过 8 MiB 就杀掉进程组，记为 `OUTPUT_TOO_LARGE`。
- **超时**：分三层。
  1. 运行器按墙钟杀掉子进程组，这样能拿到已有的输出，分类也准；
  2. RLIMIT_CPU 兜底；
  3. executor 在截止时间加 3 秒后 `docker kill`。
- **结果帧**：
  - 运行器在 stdout 上写一行紧凑的 JSON，正好 7 个键，以 `\n` 结尾，写完以退出码 0 退出；
  - 其余退出码都不写帧：10 是空等超时，或者请求之前 stdin 就关了；11 是请求不合协议；12 是隔离或工作目录设不起来。executor 一律记 `RUNNER_ERROR`，退出码记进执行日志；
  - stderr 只放运行器自己的诊断信息，executor 不收。

  ```json
  {"v": 1, "status": "failed", "output": null,
   "error": {"code": "CODE_ERROR", "type": "ValueError", "message": "…", "traceback": "…"},
   "stdout": {"text": "…", "truncated": false, "total_bytes": 812},
   "stderr": {"text": "…", "truncated": true, "total_bytes": 90412},
   "analysis": null}
  ```

  traceback 只保留用户代码的帧，去掉 `/opt/runner` 里的，最多 8 KiB。
- **只当数据看**：executor 不信结果帧。退出码、是否 OOM、耗时都以 executor 在沙箱外看到的为准；帧缺失或不合协议，记为 `RUNNER_ERROR`。用户代码伪造结果帧，最多也只能改自己这次执行的输出，而输出本来就由它决定。

### 5.5 预热池

- **池键**：镜像摘要、运行时名、资源档。M3 有 2 个运行时、3 个档，共 6 个池。每个池保持 `WARM_POOL_SIZE` 个空闲容器；用得少的档可以配成 0，用到时冷启动。
- **一次性**：
  - 出池是原子操作；
  - 容器的状态只能往前走：创建、空闲、取出、运行、结束或被杀、已删除；
  - 空闲容器里没有任何代码、密钥和令牌。
- **回收**：运行器空等 10 分钟后自己退出，池发现后补一个。镜像摘要变了，旧池整个回收。
- **补充**：在后台补，和冷启动共用一个创建速率上限，每秒 10 个。
- 冷启动和命中都计数，写进日志（5.6）。单机 `docker run --runtime=runsc` 一次约 0.3–0.6 秒，主要花在 Docker 本身（附录 A）。

### 5.6 并发、清理与日志

- **并发**：最多 `MAX_CONCURRENCY` 个执行同时跑；排队最多等 `QUEUE_WAIT_MS`，等不到返回 `SANDBOX_BUSY`，可以重试。
- **清理**分四层：
  1. 所有容器都带 `agentplatform.managed=1` 标签；
  2. executor 启动时（systemd 的 `ExecStartPre` 也做一次）按标签强删全部容器；
  3. 每分钟清扫一次：取出后超过「上限加 30 秒」的、空闲超过 15 分钟的，强删；
  4. 容器自带寿命：运行器等请求有超时，执行有截止时间。
- 执行 ID 不写进标签，只在 executor 的内存和日志里。
- **宿主不碰沙箱写过的东西**：宿主侧不读写 `/workspace`，也不跟随沙箱里放的符号链接。
- **日志**：
  - 不记请求体、源码、参数、配置、输出、stdout、stderr；
  - 记 `request_id`、`run_id`、`kind`、池键、是否冷启动、各阶段耗时、`error_code`、退出码；
  - 池的空闲数、命中和冷启动的次数、排队时长，每分钟记一行汇总。

### 5.7 错误码

| `error_code` | 什么时候 | 谁判定 | 可重试 |
| --- | --- | --- | --- |
| `CODE_ERROR` | 用户代码抛异常，包括语法错、导入失败、没有入口、参数和签名对不上 | 运行器 | 否 |
| `TIMEOUT` | 墙钟到了、CPU 时间用完，或者被 executor 强杀 | 运行器、executor | 否 |
| `MEMORY_LIMIT` | `MemoryError`，或者 `OOMKilled` | 运行器、executor | 否 |
| `RESOURCE_LIMIT` | 其他资源上限：写文件超限、进程数超限；或者任务准备不了，代码没有运行 | 运行器 | 否 |
| `OUTPUT_TOO_LARGE` | 结果超过 1 MiB，或者 stdout、stderr 合计超过 8 MiB | 运行器 | 否 |
| `OUTPUT_INVALID` | 根不是对象、有 NaN、不能序列化、整数越界、含 `\u0000`、嵌套太深 | 运行器 | 否 |
| `SANDBOX_BUSY` | 排队超时 | executor | 是 |
| `SANDBOX_ERROR` | 容器起不来、attach 失败、出网授权登记失败。这时用户代码还没开始跑 | executor | 是 |
| `RUNNER_ERROR` | 结果帧缺失或不合协议，运行器异常退出 | executor | 否，用户代码可能已经跑过 |
| `ISOLATION_UNAVAILABLE` | 要求的隔离级别做不到 | executor | 否 |
| `PACKAGE_INVALID`、`WORKSPACE_TOO_LARGE`、`RUNTIME_UNAVAILABLE` | 带包的执行才有，见 store-v1.md 8.1（M4） | executor、运行器 | 否 |

## 6 出网

### 6.1 容器层

先按做法一做原型，原型不通再用做法二（第 15 节第 2 项）。

**做法一：完全断网，经 Unix socket 接代理**

- 没有声明域名的执行用 `runsc`：完全断网，只有环回。
- 声明了域名的执行用 `runsc-egress`：同样断网，但能连挂进来的 Unix socket。`--host-uds=open` 只允许 connect，不允许创建。
- 运行器在沙箱里起一个 `127.0.0.1:3128` 的转发，把每个连接接到 `/run/egress.sock`。子进程环境里的 `HTTPS_PROXY`、`https_proxy`、`HTTP_PROXY`、`http_proxy` 都设成 `http://exec:<令牌>@127.0.0.1:3128`，`NO_PROXY` 置空。
- 沙箱里没有 DNS，目标域名由代理解析；没有 IPv6；原始套接字默认关闭。
- 不遵守代理变量的程序直接连不出去，这正是期望的结果。
- 沙箱没有任何对外的 IP 连通，内网、别的沙箱、宿主上的服务都无路可达。gVisor 把网络策略划在它的防护范围之外，所以不能只靠沙箱里的网络栈或代理变量（附录 A）。
- 要实测：选定的 runsc 版本下，`--host-uds=open` 和 directfs 能不能一起用。

**做法二：internal 网络，代理监听在网桥上**

- 沙箱接到一个专用的 `--internal` 网络，关掉 ICC；
- 代理在宿主上监听网桥地址；宿主的 INPUT 链只放代理端口，转发流量一律丢弃；
- 令牌另外绑定容器 IP；
- 要应对 Docker 版本之间的防火墙差异：Docker 29 的 nftables 后端没有 DOCKER-USER 链。

### 6.2 沙箱出口代理

用什么实现见第 15 节第 1 项。推荐在 executor 里自己写一个只做 CONNECT 的 asyncio 代理（实现放在 `executor/app/egress_proxy/`，见 18.1），以独立的进程和用户运行：

- **方法和端口**：只接受 `CONNECT host:443`，别的方法、别的端口返回 403。
- **令牌**：从 `Proxy-Authorization: Basic base64("exec:<令牌>")` 里取，哈希后用常数时间比较。查不到或已撤销返回 407。
- **主机名**：先转小写、去掉末尾的点、国际化域名转 punycode，再匹配；IP 字面量直接拒绝。要和这次执行授权的某个域名相同，或者匹配 `*.example.com` 这样的一级通配。
- **解析**：每个隧道只解析一次，每个地址都过拒绝名单，有一个落在名单里就整个拒绝；然后连接校验过的地址，不再解析，以防 DNS 重绑定。
- **拒绝名单**：
  - IPv4：环回、内网（RFC 1918）、CGNAT、链路本地、组播、保留、未指定；
  - IPv6：环回、ULA、链路本地、组播、IPv4 映射、NAT64、6to4、Teredo；
  - 云元数据地址；
  - executor 主机自己的地址、宿主网关、平台内部服务的地址，包括指向自家内网的公网 NAT 地址，经 `EGRESS_EXTRA_DENY_CIDRS` 配置。
  - 不放行任何内网段，`TOOLHUB_PRIVATE_CIDRS` 对它不生效。
- **限额**：每个令牌最多 8 个并发隧道，总流量 100 MiB；隧道最长到执行截止，空闲 30 秒断开；另有全局隧道上限。
- **撤销**：授权一撤销，就关掉这个令牌的所有在途隧道。
- **日志**：记执行 ID、目标主机、端口、字节数和结果，不记令牌和 `Proxy-Authorization`；错误响应里也不回显凭据。
- **不查 SNI**：域前置挡不住，第 13 节列为接受的风险。

`control.sock` 只有 executor 能连：属主 `egress`、属组 `executor`，权限 0660。一行 JSON 一条命令：

- `{"op": "register", "token_sha256": "…", "execution_id": "…", "domains": [...], "expires_at": …}`
- `{"op": "revoke", "execution_id": "…"}`

代理只存令牌的哈希。平台自己的流量（MCP、HTTP 请求节点、网页抓取）照旧走原来的 Smokescreen，不受影响。

### 6.3 令牌与授权

- **令牌**：executor 生成，`secrets.token_urlsafe(32)`，一次执行一个；有效期到执行截止加 3 秒，执行一结束就撤销。
- **传递**：令牌随 stdin 请求进沙箱，在 `env` 的代理变量里；令牌也进脱敏名单（第 7 节）。
- **`allowed_domains`**：平台按 10.4 算好下发，executor 按同样的规则再校验一遍：
  - 小写 punycode；
  - 精确主机，或以 `*.` 开头的一级通配，通配后面至少两级；
  - 不能是 IP；
  - 最多 20 个。

## 7 密钥与脱敏

- **注入**：
  - 平台把解密后的密钥放进 `ExecuteRequest.secrets`；
  - executor 不写进容器配置，随 stdin 请求交给运行器；运行器只设进子进程的环境；
  - 写进容器创建参数的 `Env`，`docker inspect` 看得到，dockerd 也会把它存进容器配置，预热池也没法预先带上。架构文档 11.3「密钥」一行照此修改（第 16 节）。
- **密钥名**：要符合 `^[A-Z][A-Z0-9_]{0,63}$`，不能和基础变量重名（`HOME`、`PATH`、`TMPDIR`、`LANG`、`PYTHON*`，以及大小写两套代理变量）。
- **第一道脱敏在 executor**：返回前处理 stdout、stderr、结果、错误信息和 traceback，名单是本次的全部密钥值和令牌。
- **第二道在平台**：写执行详情、写日志、交给模型之前，用本次发出去的密钥值再做一遍。
- **匹配规则**：
  - 对每个值本身，以及值里的每一行，分别生成变体：
    - 原文；
    - JSON 转义，`ensure_ascii` 取两种值各一份；
    - `repr` 转义；
    - URL 编码，`quote` 和 `quote_plus` 各一份；
    - HTML 转义；
    - hex，大小写各一份；
    - base64 和 URL 安全的 base64，各按三种字节对齐算一遍。
  - 短于 8 个字符的变体丢掉。短于 8 个字符的密钥在配置时就拒绝（10.4）。
  - 命中的区间合并后换成 `[已脱敏]`，不暴露原值的长度。
  - 结果先解析成 JSON，对其中每个字符串（包括键）脱敏，再重新序列化。
  - 先脱敏，后截断。
- **两份实现，一组样例**：executor 和 backend 不共享代码，各写一份 `redact.py`，共用 `docs/api/executor-fixtures/redaction.json` 里的样例，写法同 `docs/api/dsl-fixtures`。
- **只防无意的泄露**：双重 base64、逐字符打印、经网络外传都挡不住，第 13 节列为接受的风险。有意的外传，靠默认断网、域名白名单和令牌兜底。

## 8 平台侧：executor 客户端与 `run_code`

### 8.1 设置

`app/core/config.py` 已有 `executor_base_url`，再加下面几项：

| 设置 | 默认 | 说明 |
| --- | --- | --- |
| `EXECUTOR_BASE_URL` | `http://localhost:8001` | 生产和预发必须是 `https://` |
| `EXECUTOR_CLIENT_CERT`、`EXECUTOR_CLIENT_KEY` | 空 | 平台的客户端证书，生产和预发必填 |
| `EXECUTOR_CA_BUNDLE` | 空 | 签发 executor 服务端证书的 CA |
| `EXECUTOR_CONNECT_TIMEOUT_MS` | `2000` | — |

生产和预发缺证书，或者地址不是 `https://`，启动时就拒绝，做法同 `EGRESS_PROXY_URL`。

### 8.2 客户端（`app/toolhub/executor/client.py`）

- 一个应用级的 `httpx.AsyncClient`，api 关停时关掉；不走出口代理，executor 在执行区，直连。
- 发 protobuf，编解码用 `app/core/transport/codecs.py`；读超时取 `limits.timeout_ms` 加 5 秒。
- 被取消时（运行取消、整次运行超时）关掉连接，executor 随即杀掉容器。
- 不自动重试。连接失败、503、`SANDBOX_BUSY`、`SANDBOX_ERROR` 都映射成可重试的错误码，要不要重来由节点的错误策略或者模型决定。
- 平台出口代理的拒绝名单加上 executor 的地址，HTTP 请求节点和 MCP 都访问不到它（第 13 节有测试）。

### 8.3 `ToolhubService.run_code(call, ctx)`

写法同 `http_request`（toolhub-v1.md 8.6），runtime 经 `ctx.toolhub` 调用，不直接连 executor。

```python
@dataclass(frozen=True, slots=True)
class StreamText:
    text: str  # 脱敏、截断后的文本
    truncated: bool
    total_bytes: int


@dataclass(frozen=True, slots=True)
class CodeCall:
    source: str
    arguments: Mapping[str, Any]
    timeout_ms: int  # 节点配置
    memory_mb: int = 256


@dataclass(frozen=True, slots=True)
class CodeCallResult:
    status: Literal["succeeded", "failed", "timeout"]
    output: Mapping[str, Any] | None
    error_code: str | None  # 8.4 左列，executor 的错误码
    error_message: str | None
    traceback: str | None
    stdout: StreamText
    stderr: StreamText
    elapsed_ms: int
```

- 超时取 `call.timeout_ms` 和 `ctx.deadline` 剩余时间中较小的那个。
- `kind` 是 `CODE`，`isolation` 是 `SANDBOX`；没有密钥、配置和域名；`request_id` 是 `ctx.idempotency_key`。
- 同 `call_operation`，不抛业务异常，结果都放在 `CodeCallResult` 里返回。

### 8.4 错误码映射

runtime 的 `RunErrorCode` 新增五个：`CODE_FAILED`、`CODE_TIMEOUT`、`CODE_RESOURCE_LIMIT`、`CODE_OUTPUT_INVALID`、`SANDBOX_UNAVAILABLE`。只有 `SANDBOX_UNAVAILABLE` 进 `RETRYABLE_NODE_ERRORS`。

| executor 的错误码 | 代码节点的 `error_code` | 节点能否重试 |
| --- | --- | --- |
| `CODE_ERROR` | `CODE_FAILED` | 否 |
| `TIMEOUT`；平台等响应读超时 | `CODE_TIMEOUT` | 否 |
| `MEMORY_LIMIT`、`RESOURCE_LIMIT`、`OUTPUT_TOO_LARGE`；413 | `CODE_RESOURCE_LIMIT` | 否 |
| `OUTPUT_INVALID`；平台侧发现输出类型不对 | `CODE_OUTPUT_INVALID` | 否 |
| `SANDBOX_BUSY`、`SANDBOX_ERROR`、连接失败、503 | `SANDBOX_UNAVAILABLE` | 是 |
| `RUNNER_ERROR`、`ISOLATION_UNAVAILABLE`、平台判定的 `EXECUTOR_ERROR`（17.3）、其他 | `INTERNAL_ERROR` | 否 |

不沿用已有的 `OUTPUT_INVALID`：它在可重试的名单里，模型的输出不合格时重试有意义；代码节点的输出不合格是确定性的，重试没用。

## 9 代码节点

### 9.1 DSL（`app/agent/dsl/nodes/code.py`）

```python
class CodeInput(DslModel):
    name: VarName = ""
    value: ValueOrRef | None = None


class CodeOutput(DslModel):
    name: VarName = ""
    type: VarType = VarType.STRING


class CodeConfig(DslModel):
    language: Literal["python3"] = "python3"
    code: CodeSource = DEFAULT_CODE  # 最多 65536 个字符
    inputs: list[CodeInput]  # 默认一个 arg1，最多 20 个
    outputs: list[CodeOutput]  # 默认一个 result（string），最多 20 个
    timeout_ms: int = 30000  # 1000–300000
```

默认代码：

```python
def main(arg1: str) -> dict:
    return {"result": arg1}
```

- **规格**：
  - `milestone="M3"`，对话型、任务型都能用，能放进容器；
  - `supports_error_policy=True`；
  - 输出就是 `outputs` 里声明的那些；出口是 `out`，选了失败分支时另有 `error`；
  - `ref_sites` 是各个输入的 `value`。
- agent-v1.md 第 3.5 节占住的 `code` 转成正式的类型。M3.1 合入时 `CURRENT_MILESTONE` 改为 `"M3"`，同时开放这个节点。
- `Milestone` 不加 M3.1、M3.2：要按里程碑开放的只有代码节点，函数工具不是节点。

### 9.2 校验

名字沿用 `validation/common.py` 的 `check_names`：依次查必填、格式、保留名、重复。

| 规则 | 问题码 | 路径 |
| --- | --- | --- |
| 输入名、输出名为空 | `FIELD_REQUIRED` | `/config/inputs/<i>/name`、`/config/outputs/<i>/name` |
| 不符合 `^[a-z][a-z0-9_]{0,63}$` | `FIELD_INVALID` | 同上 |
| 输入名是 Python 关键字，如 `class`、`def`；输入名要当参数名用 | `HANDLE_RESERVED` | `/config/inputs/<i>/name` |
| 输出名用了 `error_code`、`error_message`（失败分支要用） | `HANDLE_RESERVED` | `/config/outputs/<i>/name` |
| 输入名重复、输出名重复 | `NAME_DUPLICATE` | 同上 |
| 输出类型是 `file` 或 `array[file]` | `FIELD_INVALID` | `/config/outputs/<i>/type` |
| 输入没填值 | `FIELD_REQUIRED` | `/config/inputs/<i>/value` |
| 代码为空 | `FIELD_REQUIRED` | `/config/code` |
| 引用不存在、引用的类型 | 通用的引用校验 | — |

平台不检查语法，也不读签名，因为平台进程不解析用户代码。`main` 的参数和输入对不上时，运行时报 `CODE_FAILED`，消息里是 Python 的 `TypeError`。

### 9.3 运行（`app/runtime/nodes/code.py`）

1. 按输入取值：常量直接用，引用从变量池里取，组成 `arguments`。
2. 调 `ctx.toolhub.run_code(CodeCall(...), tool_ctx)`，`call_id` 固定为 `"node"`。
3. 成功时按声明逐项校验输出：
   - 声明了的键必须都在，多出来的键丢掉；
   - 类型：`string`；`number` 是整数或小数，不含布尔；`boolean`；`object`；各种数组的元素逐个查；
   - 不符就失败，报 `CODE_OUTPUT_INVALID`，消息写第一个不符的键和期望的类型。
4. 失败时按 8.4 给错误码。错误消息用 executor 给的，已脱敏，截到 2000 个字符。

- 不发 `tool.call`、`tool.result`，不会暂停。
- 幂等键照常算，作为 `request_id` 发给 executor。

### 9.4 执行详情与调试

- `detail.code` 记 `stdout`、`stderr`、`stdout_truncated`、`stderr_truncated`、`traceback`、`elapsed_ms`：
  - stdout、stderr 各存前 8 KiB，是在 executor 给的 64 KiB 上再截；
  - traceback 最多 8 KiB；
  - 都是脱敏后的。
- 单节点试跑、从这里往下跑都不用改。
- 代码节点的超时取节点的设置和整次运行剩余时间中较小的那个。

## 10 函数工具（M3.2）

### 10.1 表（迁移 0012）

**`installed_tool`**：

- `type` 加 `function`，`source` 是 `manual`；
- 地址、认证、同步相关的列（`server_*`、`auth_kind`、`auth_header_names`、`protocol_version`、`server_discovery`、`server_info`、`sync_*`、`last_synced_at`、`next_sync_at`、`last_sync_error`）在函数工具上为空或取默认值；CHECK 约束按 `type` 分开写；
- `timeout_ms`、`max_concurrency`、`rate_limit_per_minute`、`credential_mode` 照旧用，含义和 MCP 工具相同。超时也就沿用这一列的范围 1000–300000、默认 30000，改了不用重新发布；
- 新增 `config`（jsonb）：工具级的非密钥配置值；
- `secret_enc` 存工具级的密钥配置，是一个 JSON 对象，信封加密，AAD 不变；
- 新增 `secret_hints`（jsonb）：函数工具每项密钥一个脱敏提示。MCP 工具照旧用 `secret_hint`。`tool_binding` 同样加这一列；
- 新增 `current_version_id`（str(64)）：当前版本，还没发布过时为空。

**`tool_function_draft`**：每个函数工具一行。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `tool_id` | str(64) | 主键，外键到 `installed_tool`，级联删除 |
| `operation` | str(64) | 操作名，`^[a-z][a-z0-9_]{0,63}$`，第一次发布后不能改 |
| `description` | str(1024) | 给模型看的说明 |
| `source` | text | 代码，最多 256 KiB |
| `input_schema`、`config_schema` | jsonb | 10.3、10.4 |
| `output_schema` | jsonb | 可空，10.3 |
| `allowed_domains` | jsonb | 字符串数组，10.4 |
| `memory_mb` | int | 资源档之一，默认 256 |
| `side_effect` | bool | 有外部副作用，默认 true，和 MCP 操作的默认一样。为 true 时调用一律要确认（toolhub-v1.md 第 0 节） |
| `updated_by`、`version`、`updated_at` | — | `version` 是乐观锁 |

**`tool_function_version`**：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str(64) | 主键，`fnv_…` |
| `tool_id` | str(64) | 外键，级联删除 |
| `number` | int | 从 1 起，工具内递增；`(tool_id, number)` 唯一 |
| 草稿里的各列 | — | 发布时从草稿复制：`operation`、`description`、`source`、三份 schema、`allowed_domains`、`memory_mb`、`side_effect` |
| `source_sha256` | char(64) | — |
| `analysis` | jsonb | 发布时 analyze 的结果 |
| `note` | str(200) | 发布说明，可空 |
| `created_by`、`created_at` | — | — |

**`tool_operation`**：函数工具只有一行，`name` 取当前版本的 `operation`。

- `current_definition`、`approved_definition` 都取当前版本：`{title, description, inputSchema, outputSchema, annotations: {}}`，`title` 就是操作名；两个哈希随之更新；
- `review_status` 恒为 `approved`，`approved_by`、`approved_at` 取发布人和发布时间；
- `side_effect` 取版本的值，`side_effect_source` 是 `admin`。

绑定、函数名、确认、限流、熔断都沿用 toolhub-v1.md 第 7 节、4.3。

### 10.2 编写、发布与回滚

- **新建**：`POST /tools/functions`，带 `name`、`description`。建出工具和草稿，草稿里是下面的默认代码。这时还没有操作，不能调用。
- **改草稿**：`PUT /tools/{id}/function`，带 `If-Match`。不影响线上。草稿改了第一次发布后的操作名，返回 400 `FUNCTION_OPERATION_IMMUTABLE`。
- **发布**：`POST /tools/{id}/function/publish`，可以带 `note`。
  1. 校验草稿（10.3、10.4 的规则）；
  2. 在沙箱里对草稿跑一次 analyze，核对签名（10.3）；
  3. 建版本，`current_version_id` 指向它，写操作的定义，写 outbox `toolhub.operations.changed`；
  4. 审计 `toolhub.function.publish`。

  发布后，所有绑定马上用新版本（第 15 节第 5 项）。
- **回滚**：`POST /tools/{id}/function/versions/{version_id}/activate`。当前版本指回这个旧版本，操作的定义跟着换，写 outbox，审计 `toolhub.function.activate`。
- **默认代码**：

  ```python
  def main(*, text: str, ctx) -> dict:
      """把文本转成大写。

      Args:
          text: 要转换的文本
      """
      return {"result": text.upper()}
  ```

### 10.3 签名、schema 与 analyze

- **签名**：`def main(*, <参数…>, ctx) -> dict`，可以是 `async def`。参数都写成仅关键字参数；`ctx` 是保留名，可以不写，不进 schema。
- **`input_schema` 只用「可移植子集」**。各家模型对工具 schema 的支持差别很大，所以平台定一个子集，并且在平台侧按完整 schema 再校验一次参数：
  - 根是 `type: object`，写 `additionalProperties: false`；
  - 属性的 `type` 取 `string`、`integer`、`number`、`boolean`、`array`、`object`；可选的属性写在 `required` 之外；
  - 可以用 `description`、`enum`、`default`、`items`、`properties`、`required`、`minimum`、`maximum`、`minLength`、`maxLength`、`maxItems`；
  - 不能用 `$ref`、`oneOf`、`anyOf`、`allOf`、`not`、`if`、`patternProperties`，不能递归；
  - 嵌套不超过 3 层，属性不超过 50 个；
  - 不合规返回 400 `FUNCTION_SCHEMA_INVALID`，`issues` 里带 JSON Pointer 路径。
- **`output_schema`**：同样的子集，可以为空，为空时只要求结果是对象。
- **analyze**：
  - 执行时 `kind` 是 `ANALYZE`：导入模块，读入口的签名和 docstring，按类型注解生成每个参数的 schema 草稿。认得出的注解有 `str`、`int`、`float`、`bool`、`list[...]`、`dict`、`Literal[...]`、`X | None`。导入时模块顶层的代码会执行，但这发生在断网的沙箱里。
  - 发布时核对：
    - 入口存在，可以调用；
    - 除 `ctx` 以外的参数，正好是 `input_schema.properties` 的键；
    - 没有默认值的参数，正好是 `required`；
    - 没有仅位置参数，没有 `*args`、`**kwargs`。

    对不上返回 400 `FUNCTION_SIGNATURE_MISMATCH`，列出差异。
  - 编辑页的「从代码生成」也调它（`POST /tools/{id}/function/analyze`），生成的 schema 和说明只当草稿填进编辑器，由人确认后保存。

### 10.4 配置、密钥与出网

- **`config_schema`**：
  - 对象，`properties` 的每一项是 `string`、`number`、`integer`、`boolean` 之一，可以带 `title`、`description`、`default`；
  - 标 `x-secret: true` 的是密钥，只能是 `string`；
  - 属性名符合 `^[a-z][a-z0-9_]{0,63}$`，最多 20 项；转成大写后不能和基础变量重名（第 7 节），如 `home`、`path`、`https_proxy`，也不能以 `agentpkg_` 开头（技能脚本的运行器变量，store-v1.md 8.2）。
- **值存在哪**：
  - 工具是 `shared`：值在工具上，非密钥的在 `installed_tool.config`，密钥在 `secret_enc`；
  - 工具是 `per_binding`：值在绑定上，非密钥的在 `tool_binding.config_override`，密钥在 `tool_binding.secret_enc`；
  - 修改：工具级用 `PUT /tools/{id}/function/config`；绑定的修改接口加 `config`、`secrets` 两项。密钥只写不读，接口只给提示；
  - 密钥值短于 8 个字符，返回 400 `SECRET_TOO_SHORT`；
  - 存着的密文解不开时，重新填写当作没有旧值：只留这次填的，其余的一起清掉，审计里列出项名。只改非密钥配置时不解密，密文不动。
- **调用时怎么给**：
  - 非密钥配置合成 `config_json`，用户代码从 `ctx.config` 读；
  - 密钥放进 `secrets`，环境变量名是属性名转大写；用户代码用 `ctx.secret("api_key")`，也可以直接读 `os.environ["API_KEY"]`。
- **缺配置**：和「`per_binding` 的绑定没有凭据」一样处理。toolhub-v1.md 2.7「能不能调用」加两条：函数工具发布过；必填的配置都有值。不满足时，运行时复查和调用都报 `TOOL_UNAVAILABLE`；配好后立即恢复，不用重新发布。
- **出网**：
  - `allowed_domains` 最多 20 项，规则同 6.3；
  - 只放公网，端口只有 443；
  - 为空时完全断网，用 `runsc`；不为空用 `runsc-egress`。

### 10.5 调用

`call_operation` 前面几步照旧（toolhub-v1.md 8.4：取数、校验参数、限流、并发、熔断），到了「调用」一步按工具类型分派。函数工具这样调：

1. 取当前版本，不缓存。
2. 合成配置和密钥（10.4）。
3. 调 executor：
   - `kind` 是 `FUNCTION`，`request_id` 是 `ctx.idempotency_key`；
   - 超时取工具的 `timeout_ms` 和 `ctx.deadline` 剩余时间中较小的那个，内存档取版本的设置；
   - `allowed_domains` 取版本的设置。
4. 成功时，有 `output_schema` 就按它校验。不合格当作失败，报 `TOOL_FAILED`；合格的放进 `ToolCallResult.data`，`text` 是它的 JSON，截到平台上限。
5. 失败时：

   | executor 的错误码 | `ToolCallResult` |
   | --- | --- |
   | `CODE_ERROR` | `failed`，`TOOL_FAILED`；`error_message` 写「函数出错：<异常类型>：<消息>」，交给模型 |
   | `TIMEOUT` | `timeout`，消息写「调用超时，函数可能已经运行过」 |
   | 资源类、输出类 | `failed`，`TOOL_FAILED` |
   | `SANDBOX_*`、`ISOLATION_UNAVAILABLE`、`PACKAGE_INVALID`、`RUNTIME_UNAVAILABLE`、连接失败 | `failed`，`TOOL_FAILED`，消息写「执行服务暂时不可用，函数没有运行」 |
   | `RUNNER_ERROR`、`EXECUTOR_ERROR` | `failed`，`TOOL_FAILED`，消息写「执行服务没有返回结果，函数可能已经运行过」 |
   | 其他 | `failed`，`TOOL_FAILED` |

6. 平台侧做第二道脱敏（第 7 节），然后写 `last_call_error`、审计和指标。

- 熔断（toolhub-v1.md 4.3）只计 `SANDBOX_*`、连接失败和超时，用户代码抛的异常不计。
- 有副作用的操作照旧要确认。
- 幂等键经 `ctx.idempotency_key` 交给用户代码，调外部接口时可以带上。

### 10.6 试运行

- `POST /tools/{id}/function/test`，请求体 `{arguments, target: "draft" | "current", config, secrets}`。
- 默认用工具级的配置和密钥。`config`、`secrets` 可选，只在这一次覆盖工具级的值，不保存；`per_binding` 的工具、草稿里新加的配置项都这样填。
- 在真实的沙箱里跑，资源限制和出网规则都和正式调用一样。
- 返回：输出、按 `output_schema` 校验的结果、stdout、stderr（脱敏、截断）、traceback、耗时、`error_code`。
- 要 `tool.manage`。审计 `toolhub.function.test`，用 `record_detached`，成功和失败都记；摘要里不放参数和输出。
- 试运行会真的执行，有外部写操作的照样会写，提示紧贴按钮（11.3）。

### 10.7 接口与权限

| 接口 | 权限 | 说明 |
| --- | --- | --- |
| `POST /tools/functions` | `tool.manage` | 新建 |
| `GET /tools/{id}/function` | `tool.manage` | 草稿，含代码 |
| `PUT /tools/{id}/function` | `tool.manage` | 改草稿 |
| `POST /tools/{id}/function/analyze` | `tool.manage` | 从代码生成 schema 草稿 |
| `POST /tools/{id}/function/test` | `tool.manage` | 试运行 |
| `POST /tools/{id}/function/publish` | `tool.manage` | 发布 |
| `GET /tools/{id}/function/versions` | `tool.read` | 版本列表，不含代码 |
| `GET /tools/{id}/function/versions/{version_id}` | `tool.manage` | 某个版本，含代码 |
| `POST /tools/{id}/function/versions/{version_id}/activate` | `tool.manage` | 回滚 |
| `PUT /tools/{id}/function/config` | `tool.manage` | 工具级的配置和密钥，按当前版本的 `config_schema` 校验，还没发布时按草稿的 |

- 看代码要 `tool.manage`：代码里可能有业务逻辑，只给 `tool.read` 的人看元数据。
- 新接口要能被 `tests/security/test_iam_route_coverage.py` 覆盖到。
- 新错误码：
  - 400：`FUNCTION_SCHEMA_INVALID`、`FUNCTION_SIGNATURE_MISMATCH`、`FUNCTION_OPERATION_IMMUTABLE`、`SECRET_TOO_SHORT`；
  - 404：`FUNCTION_VERSION_NOT_FOUND`；
  - 409：`FUNCTION_NOT_PUBLISHED`，还没发布就试运行当前版本；
  - 503：`EXECUTOR_UNAVAILABLE`，analyze、试运行、发布时 executor 不可用。

### 10.8 审计、计量与停用

- **审计动作**：`toolhub.function.update`、`toolhub.function.publish`、`toolhub.function.activate`、`toolhub.function.test`、`toolhub.function.config`。新建沿用 `toolhub.tool.create`。摘要里不放代码和密钥。
- **计量**：沿用工具调用的指标，另记 executor 的耗时和错误码。
- **停用、删除、引用、授权**：都和 MCP 工具一样，见 toolhub-v1.md 7.3、9.1 和第 11 节。

## 11 后台页面

页面遵守 AGENTS.md 的界面规范：页头只有标题，计数只在分页条，筛选不加标签，空态一句话，风险提示紧贴按钮或放在确认弹窗里。

### 11.1 代码节点（`workflow/nodes/code/`）

- **卡片**：显示「Python」和输出名。
- **面板**：
  - 代码：CodeMirror 的 Python 模式，可以放大编辑。新依赖 `@codemirror/lang-python`、`@codemirror/language`；
  - 输入：每行是名称加 `ValueOrRefInput`，最多 20 个；
  - 输出：每行是名称加类型（不含文件类型），最多 20 个；
  - 超时：数字框，1–300 秒；
  - 错误策略照旧，用 `ErrorPolicyFields`。
- 前端不检查语法。

### 11.2 步骤详情

代码节点的步骤分两块等宽显示 stdout 和 stderr，截断的标「已截断」；出错时显示 traceback。

### 11.3 函数工具（`views/tools/function/`）

- **工具列表**：
  - 「注册」旁边加「新建函数工具」，对话框里填名称和说明；
  - 加「类型」列，显示「MCP」「函数」；函数工具的地址列为空。
- **工具详情**：页头右侧的按钮去掉「同步」，其余照旧。页签是「代码」「版本」「设置」「授权」「引用」，后三个沿用 MCP 工具的（toolhub-v1.md 12.4）。
  - **代码**：
    - 左边是代码编辑器；
    - 右边是操作名、说明、参数 schema、输出 schema、配置 schema、允许的域名、内存档、副作用开关。三份 schema 用 JSON 编辑器（新依赖 `@codemirror/lang-json`），问题按路径标在编辑器里；
    - 工具栏：保存、从代码生成、试运行、发布。操作名第一次发布后只读；
    - 发布弹窗：填发布说明，显示草稿和当前版本的差异。副作用从「有」改成「没有」时，弹窗里写明「调用前不再询问用户」，同 MCP 工具。
  - **试运行**：抽屉。参数用 JSON 编辑器，按 `input_schema` 给出初值；结果区显示输出、校验结果、stdout、stderr、traceback、耗时。「运行」按钮旁写明「会真实执行，包括对外的写操作」。
  - **设置**：基本设置的表单和 MCP 工具相同，含超时、并发、限流、凭据归属；连接卡片换成配置卡片，按 `config_schema` 生成表单，密钥只写不读，显示提示。
  - **版本**：
    - 表格列是版本号、说明、发布人、发布时间，当前版本标「当前」；
    - 每行可以「查看代码」「设为当前」。「设为当前」的确认弹窗写明所有绑定马上改用这个版本。
- 绑定函数工具和绑定 MCP 工具走同一套界面；`per_binding` 的函数工具，在绑定上填配置和密钥。
- 文案放在 `locales/tools/`。

## 12 开发环境与 CI

- **开发机**：Windows 加 Docker Desktop，没有 runsc。
  - executor 用 `EXECUTOR_SANDBOX_RUNTIME=runc`。只有 `EXECUTOR_APP_ENV=dev` 允许，启动日志和 `/readyz` 里写明 `runtime=runc`；生产和预发的配置下拒绝启动，也不会自动回退。
  - executor 跑在 compose 里：`deploy/compose/docker-compose.dev.yml` 加 `executor`、`sandbox-egress` 两个服务，放在 profile `executor` 下。executor 挂 `/var/run/docker.sock`；代理的 socket 放在命名卷里，因为 Docker Desktop 上绑定挂载的目录里建不了 socket。
  - 后端在本机连 `EXECUTOR_BASE_URL=http://localhost:8001`，开发环境不开 mTLS。
- **三类测试**：
  - 单元测试：用 `fake` 驱动，测运行器和代理规则的纯函数，在哪都能跑；
  - `sandbox` 标记：要真的 Docker，runc 也行。executor 的镜像里没有测试依赖，在开发机上另起一个装了 uv 的 Linux 容器来跑，挂上 docker.sock 和源码，命令见 `deploy/README.md`；
  - `gvisor` 标记：只在有 runsc 的 Linux 上跑，找不到 runsc 就跳过。第 13 节的隔离和出网测试都属于这一类。
- **CI**：要在 GitHub Actions 的工作流目录里加一个 job。那是受保护文件，由你来加，步骤见附录 B：
  - ubuntu-24.04；
  - 装钉住版本的 runsc：校验 sha512，用 `runsc install` 注册两个运行时，reload docker；
  - 构建运行镜像，跑 `pytest -m "sandbox or gvisor"`。
- **钉版本**：CI 和生产钉同一个 runsc 发布日期，日志里打印 `runsc --version`。

## 13 安全测试与验收

安全测试只验证本平台沙箱的限额和隔离是否生效，用最小、无害的探测。例如超出内存档、进程数到上限、超时、写只读目录被拒、读不到别的执行的文件。

不做这几件事：
- 不写真实的容器逃逸或 gVisor 逃逸的利用代码；
- 不查找、复现公开漏洞的利用方法；
- 不访问外部的真实目标。

测试用到的网络目标都由测试自己搭建：本地的测试服务、受控的解析结果。需要一个公网地址时，用文档保留地址（如 192.0.2.1）代替。

### 13.1 隔离（M3.1）

- 执行 A 在 `/workspace` 里写的文件，执行 B 读不到；同时在跑的两个执行，在 `/proc` 里互相看不到对方的进程。
- 写根文件系统失败；写满 `/workspace` 得到 ENOSPC；在 `/workspace` 上执行文件失败。
- 资源超限：
  - 分配超过内存档，进程被杀，归为 `MEMORY_LIMIT`。顺带验证 runsc 下 `OOMKilled` 能不能如实观测到；
  - 起进程到进程数上限时被挡住；
  - CPU 空转被超时杀掉。
- 子进程打不开 `/proc/1/fd/*`。打印伪造的结果帧、调 `os._exit(0)`，都得不到成功的结果。
- 起子进程被拒（第 15 节第 11 项）。
- 执行正常结束、超时、executor 被 `kill -9` 后重启，这三种情况之后宿主上都没有残留容器。
- 断网：容器里只有 `lo` 网卡；连文档保留地址 192.0.2.1 失败。不去连真实的域名、内网地址和元数据地址：隔离一旦失效，这些探测就真的打出去了。

### 13.2 出网（M3.2）

- 不经代理直连，下面这些测试自己起的目标全部连不上：文档保留地址（代替公网 IP）、测试在宿主网关上另起的端口（代理以外的端口）、另一个测试沙箱。
- 内网段和元数据地址（169.254.169.254、100.100.100.200）不去真的连，查配置来验证：沙箱网络里没有到这些地址的路由，沙箱出口代理的拒绝名单里有它们。
- 「授权域名」指测试自己起的本地 HTTPS 服务，域名由测试控制解析，不连真实的第三方服务。
- 经代理：
  - 授权域名的 443 端口能连通；
  - 这些都被拒绝：授权域名的 22 端口、未授权的域名、IP 字面量、明文 http、解析到内网地址的授权域名（测试里控制解析结果）。
- 令牌：别的执行的令牌、过期的令牌、已撤销的令牌都被拒绝；执行结束后，在途隧道都被关掉。
- 平台的 HTTP 请求节点和 MCP 访问 executor 的地址，被平台出口拒绝。

### 13.3 密钥（M3.2）

- 准备一个已知的密钥，让用户代码用这些方式带出来：
  - 打印：原样、逐行、JSON 转义、base64 的三种对齐、URL 编码、hex；
  - 放进返回值；
  - 写进异常消息。
- 然后检查这些地方，原文和变体都不能出现：executor 的响应、`run_step`、平台和 executor 和代理的日志、`docker inspect` 的结果、宿主上的容器日志目录。
- 出网令牌按同样的方式查一遍。
- 另写一个双重 base64 的用例，注明「已知挡不住，属于接受的风险」。
- 短于 8 个字符的密钥保存时被拒绝。

### 13.4 接受的风险

- **有意的外传**：双重 base64、逐字符打印之类挡不住，靠断网、域名白名单和令牌兜底。
- **域前置**：代理只比 CONNECT 里的主机名，不比 TLS 里的 SNI 和 Host。
- **gVisor 自身的漏洞**：靠钉版本、只用平台构建的镜像、跟进发布记录来缓解。

### 13.5 平台侧的测试

- 代码节点：DSL 的默认值和规格、校验、运行（`FakeNodeContext` 加一个假的 `run_code`）、输出类型校验、错误码映射、执行详情的截断。
- `run_code` 和函数工具的调用：用假的 executor 客户端；超时取较小值；取消时关掉连接；第二道脱敏。
- 函数工具：可移植子集的校验、签名核对、发布和回滚、配置和密钥的存储、试运行的权限和审计。
- 两边的 `redact.py` 都过 `docs/api/executor-fixtures/redaction.json`。
- 新接口被 `tests/security/test_iam_route_coverage.py` 覆盖到。

## 14 代码结构与分工

```
executor/
  app/
    config.py          # 第 3 节
    main.py            # 路由、生命周期：池、清理、自检
    serve.py           # 进程入口：uvicorn，开 mTLS 时要求客户端证书
    service.py         # 启动装配、每分钟的维护
    api.py             # POST /v1/executions
    validation.py      # 4.3
    plan.py            # 一次执行的参数
    execution.py       # 5.1 的流程
    frame.py           # 读结果帧
    jsonsafe.py
    redact.py          # 第 7 节的第一道脱敏（M3.2）
    egress_client.py   # 经 control.sock 登记、撤销授权；M3.1 是总是登记失败的实现
    sandbox/
      driver.py        # 窄接口：create、start、attach、wait、kill、remove、list
      docker.py        # aiodocker 实现
      fake.py          # 单元测试用
      spec.py          # 5.2 的容器参数
      pool.py          # 5.5
      reaper.py        # 5.6 的清理
      selfcheck.py     # 第 3 节的自检
  runner/              # 进镜像的运行器，只用标准库
    protocol.py        # 运行器和 executor 共用的常量和数据形状
    runner.py          # 1 号进程
    child.py           # 子进程入口
    supervise.py       # 起子进程、计时、杀进程组
    request.py  usercode.py  outcome.py  channel.py
    analyze.py  jsonsafe.py  streams.py  tracebacks.py
    limits.py          # rlimit、seccomp、prctl，只在 Linux 上导入
    forward.py         # 运行器里的转发（M3.2）
  egress/              # 沙箱出口代理，独立进程（M3.2）
    main.py  proxy.py  policy.py  registry.py  control.py
  images/python313/    # Dockerfile、requirements.in/.lock、.pth、check_image.py
  tests/               # tests/runner/ 是运行器的测试
    sandbox_image/     # sandbox 测试用的最小镜像（假运行器）
```

- backend：
  - `app/toolhub/executor/`：`client.py`、`errors.py`（错误码映射）、`redact.py`；
  - `app/toolhub/execution/code_calls.py`（`run_code`）、`function_calls.py`（函数工具的调用）；
  - `app/toolhub/admin/functions_service.py`、`function_schema.py`（可移植子集）、`api/functions.py`、`schemas/functions.py`、`repo/functions.py`；
  - `app/agent/dsl/nodes/code.py`、`app/agent/validation/code.py`；
  - `app/runtime/nodes/code.py`；
  - 迁移 0012。
- frontend：`apps/admin/src/workflow/nodes/code/`、`apps/admin/src/views/tools/function/`。

**M3.1 的分组**

| 组 | 文件 | 内容 |
| --- | --- | --- |
| 骨架（主控） | proto 与生成、`executor/app/config.py`、`ToolhubService` 的 `run_code` 协议和数据类、`RunErrorCode`、代码节点的规格登记、共用样例 | 契约 |
| X1 沙箱 | `executor/app/` 里除 `config.py` 以外的文件，`sandbox/` | 流程、容器、池、清理、自检。出网授权先接一个总是登记失败的实现，声明了域名的执行返回 `SANDBOX_ERROR` |
| X2 运行器与镜像 | `executor/runner/`、`executor/images/` | 运行器的三种 kind、子进程、限额、analyze |
| P1 平台与代码节点 | `app/toolhub/executor/`、`code_calls.py`，代码节点的 DSL、校验、运行 | 客户端、`run_code`、代码节点后端 |
| F1 前端 | `workflow/nodes/code/`、步骤详情 | 代码节点面板、执行详情 |

**M3.2 的分组**

| 组 | 文件 | 内容 |
| --- | --- | --- |
| X3 出口代理 | `executor/app/egress_proxy/`（见 18.1）、`egress_client.py`、`redact.py`、`runsc-egress` 的接线、运行器里的转发 | 代理、令牌、授权，executor 侧的第一道脱敏 |
| P2 函数工具后端 | toolhub 的表、迁移、admin、接口、调用、analyze、试运行、第二道脱敏 | 函数工具 |
| F2 函数工具页面 | `views/tools/` 里函数工具的部分 | 编辑、试运行、配置、版本 |

## 15 待确认（已定）

都按推荐定下（2026-12-23）。

| # | 问题 | 推荐 | 备选与取舍 |
| --- | --- | --- | --- |
| 1 | 沙箱出口代理用什么实现 | executor 里自写一个只做 CONNECT 的 asyncio 代理。和仓库其余部分同一种语言，现有的钩子、lint、代码形状检查都管得到，本机就能测 | Smokescreen v1.0.1 当库用，外面包一层 Go，这是调研的首选：沿用它的 DNS 钉住、地址分类和主机名规范化。代价是仓库要引入 Go，现有的检查都管不到 Go 代码，要补就得改受保护的 CI 和 pre-commit 配置。自写的代价是这些规则要自己写对，调研列出的坑都要写成测试 |
| 2 | 容器层怎么只放行到代理 | 做法一：完全断网，经 Unix socket 接代理。先在 Linux 上做原型 | 做法二：internal 网络加宿主防火墙。更通用，以后换 microVM 也能用，但要维护网络和防火墙规则，还要应对 Docker 版本差异 |
| 3 | 沙箱里的代码能不能访问内网业务系统 | M3 只放公网域名。内网系统经 HTTP 请求节点或 MCP，由平台去访问 | 另起一个「内网出口」实例，只放管理员批准的内网域名和网段。风险是函数代码能直接访问内网 |
| 4 | 端口 | 只放 443 | 把声明扩展成 `host:port` |
| 5 | 函数工具的版本怎么生效 | 工具级：所有绑定用当前版本，发布、回滚马上生效。这和 MCP 工具一致，也和 M4 包的「升级、回滚、吊销」在平台层面生效一致 | 智能体发布时锁定版本，同子流程：改函数不影响线上，但修一个 bug 要所有用到它的智能体重新发布。调研倾向这种 |
| 6 | 密钥怎么注入 | 随请求交给运行器，只进用户代码子进程的环境；同步修改架构文档 11.3 | 照 11.3 原文，在创建容器时用环境变量注入。`docker inspect` 看得到，预热池也用不上 |
| 7 | 高风险档 | M3 只留接口，返回 `ISOLATION_UNAVAILABLE`；M4 有了包以后再接 Kata | M3 就接 Kata：要生产主机有 KVM（裸金属，或开了嵌套虚拟化），请运维确认 |
| 8 | 分期 | 拆成 M3.1、M3.2 | 一次做完 |
| 9 | 预装的库 | 标准库，加 `httpx`、`requests`、`python-dateutil`、`pyyaml`、`numpy`、`pandas` | 只用标准库：镜像小、攻击面小，但代码节点做数据处理不方便。也可以列更多 |
| 10 | 上限和默认值 | 代码节点默认超时 30 秒，上限 300 秒；内存档 256、512、1024 MB，默认 256；结果 1 MiB；stdout、stderr 的预览各 64 KiB，执行详情里各存 8 KiB；`/workspace` 64 MiB（M4 起 72 MiB） | 调研建议默认超时 60 秒 |
| 11 | 用户代码能不能起子进程 | 不能。子进程自己装 seccomp 过滤，拒绝 `execve`；镜像里尽量不放 shell。要在 gVisor 下实测 | 允许，只靠进程数上限兜底。架构文档把「需要子进程」划为 L3 |
| 12 | 代码节点能不能联网 | 不能，调外部接口用 HTTP 请求节点 | 允许声明域名，规则同函数工具。但代码节点是搭建者写的，这等于让搭建者绕过 HTTP 请求节点的平台白名单 |
| 13 | 本机怎么验证 gVisor | 不改你的本机环境。开发机用 runc 开发模式；gVisor 相关的安全测试只在 Linux CI 上跑，需要你在工作流目录里加一个 job（附录 B）。那是受保护文件，我不能改 | 在 WSL 的 Ubuntu 里装原生 Docker Engine 和 runsc，要关掉 Docker Desktop 对它的 WSL 集成，否则两个 dockerd 冲突；或者把 runsc 装进 Docker Desktop 的虚拟机，这是社区做法，每次重启 Docker Desktop 都要重做 |
| 14 | 函数工具的 schema 怎么编辑 | JSON 编辑器，加「从代码生成」：在沙箱里按类型注解生成草稿，人确认后保存 | 表单编辑：对不熟 JSON Schema 的人友好，但嵌套对象、数组的元素不好表达 |

## 16 对现有文档的修改

`docs/` 下的几项开工前已改好；`deploy/`、`protos/` 下的随 M3.1 的代码一起改。

| 位置 | 改成 |
| --- | --- |
| `docs/architecture.md` 11.3「密钥」一行 | 随请求交给运行器，只设进用户代码进程的环境，不进容器配置 |
| 11.3「冷启动」一行 | 预热池按镜像、运行时、资源档分 |
| 11.3「网络」一行 | 沙箱用单独的出口代理，不放行任何内网段 |
| 11.3 新增一行 | 一次执行一个沙箱，任何状态都不跨执行复用；做不到要求的隔离就拒绝执行 |
| 第 6 节容器表、14.1 部署拓扑里的「出口代理」 | 拆成平台出口（Smokescreen）和沙箱出口两个 |
| 10.6 节点表「代码」一行 | 补上「断网，只能用预装的库」 |
| 第 18 章 M3 一行 | 拆成 M3.1、M3.2（第 1 节） |
| `docs/design/toolhub-v1.md` 5.1、15.1 第 4 条 | 沙箱流量不用名单文件，由 executor 按执行登记授权 |
| `docs/design/toolhub-v1.md` 2.1 | `type` 加 `function`，新列和新表见本文 10.1 |
| `docs/design/toolhub-v1.md` 2.7 | 加两条：函数工具发布过；必填的配置都有值（本文 10.4） |
| `docs/design/agent-v1.md` 3.5 | `code` 的配置见本文第 9 节 |
| `deploy/gvisor/daemon.json.example` | 两个运行时，见第 3 节 |
| `deploy/egress/whitelist.conf` | 注明只给平台出口用，沙箱出口的拒绝名单另配 |
| `protos/executor/v1/executor.proto` | 见 4.1 |

## 17 M3.1 实现时定下的细节

### 17.1 executor 的沙箱层（`executor/app/`）

- **模块**：
  - `api.py` 是接口，`validation.py` 做 4.3 的校验，`execution.py` 是 5.1 的流程；
  - `frame.py` 读结果帧；`plan.py` 定一次执行的参数；
  - `service.py` 管启动装配和每分钟的维护；
  - `egress_client.py` 在 M3.1 是总是登记失败的实现；
  - `serve.py` 是进程入口；
  - `sandbox/` 下：`driver.py` 是窄接口，`docker.py` 用 aiodocker 实现，`fake.py` 给单元测试用，另有 `spec.py`、`pool.py`、`reaper.py`、`selfcheck.py`。
- **新增的设置**：
  - `EXECUTOR_EXTRA_LABELS`：给容器多打的标签，测试用；
  - `EXECUTOR_RUNSC_PATH`：默认 `/usr/local/bin/runsc`；
  - `EXECUTOR_RUNSC_MIN_RELEASE`：`YYYYMMDD`；
  - `EXECUTOR_HOST`：默认 127.0.0.1，服务镜像里设成 0.0.0.0；
  - `EXECUTOR_PORT`：默认 8001。
- **池**：
  - 池键多一项「是否出网」，写成 `runc/256`、`runc-egress/256`。runc 开发模式下，两种网络方式的容器不会混进同一个池。M3.1 不预热出网的池；
  - 池键里的镜像是自检时解析出的本地镜像 ID。每分钟维护时重新解析一次，变了就整池回收，对应开发机上重建了镜像标签的情况；
  - 创建速率每秒最多 10 个，冷启动和补池共用；
  - 空闲 540 秒就提前换掉，因为运行器空等 600 秒会自己退出。
- **清扫**：每 60 秒一次。
  - 强删这几种：取出后超过截止时间加 30 秒的、空闲超过 15 分钟的、空闲但已经不在运行的；
  - 不在登记里、建了超过 60 秒的也删。
- **请求校验**：比 4.3 多查下面这些，不合格的都返回 422：
  - `entry` 不超过 128 个字符，而且是 NFKC 规范形式；
  - 只有函数工具能声明域名。域名至少两级，不能是 IP，顶级不能是纯数字；
  - `timeout_ms` 至少 1；`memory_mb` 为 0 时取最小档；
  - 参数里不能有非有限的数和孤立代理项；
  - 编码后的整行连换行不超过 `REQUEST_MAX_BYTES`；声明了域名时，给 M3.2 的代理变量预留 1 KiB。

  另外：空的 `arguments_json`、`config_json` 按 `{}` 处理；字符串字段里有不合法的 UTF-8 时，protobuf 就解不开，返回 400。
- **状态码**：
  - 请求体超过 1 MiB：413 `REQUEST_BODY_TOO_LARGE`；
  - Content-Length 不合法：400 `INVALID_CONTENT_LENGTH`；
  - 没就绪：503 `EXECUTOR_NOT_READY`；
  - 平台断开：取消这次执行，容器在后台强删；响应记 499，只进访问日志。
- **启动**：生产和预发下，基线或自检不过就拒绝启动。开发环境自检不过照样起来，但不就绪；自检不自动重试，要重启。
- **结果帧**：
  - 读取上限 `FRAME_MAX_BYTES` 约 3.9 MiB，按 JSON 转义的最坏情况算；
  - 键必须正好是协议里的 7 个；
  - OOMKilled 优先判 `MEMORY_LIMIT`；退出码不是 0 时，帧再合规也判 `RUNNER_ERROR`；
  - `duration_ms` 从写完请求开始量，到 stdout 读到 EOF 为止。
- **容器参数**：
  - 比 5.2 多 `IpcMode=private`、`Hostname=sandbox`、`Init=false`；
  - 容器的 `TMPDIR` 是 `/workspace/tmp`，目录由运行器建；
  - executor 不半关 stdin（aiodocker 不支持），运行器读完一行就开始，不等 EOF；
  - 运行器自己的 stderr 没人收：日志驱动是 none，也不 attach stderr。要让平台看到的都放进结果帧。
- **runsc 自检**：
  - 两个运行时的路径都要等于 `EXECUTOR_RUNSC_PATH`；
  - 都要带 `--network=none`，只有 `runsc-egress` 带 `--host-uds=open`；
  - 不能带 `allow-flag-override`、`ignore-cgroups`、`net-raw`、`oci-seccomp` 和任何 TESTONLY 参数；
  - 从 `runsc --version` 解析出 `release-YYYYMMDD`，早于 `EXECUTOR_RUNSC_MIN_RELEASE` 算不过；runsc 模式下这项设置为空也算不过。
- **日志**：每次执行一行，只有 ID、池、是否冷启动、各阶段耗时、错误码、退出码。平台给的 `request_id`、`run_id` 去掉特殊字符，截到 64 个字符。
- **开发环境**：
  - 服务镜像以非 root 用户运行；
  - compose 里映射 `127.0.0.1:8001`，`group_add` 取 `DOCKER_SOCKET_GID`，Docker Desktop 上是 0；
  - 镜像里不写 HEALTHCHECK，因为开了 mTLS 以后探针要带证书。开发环境的探针写在 compose 里。
- **测试**：
  - sandbox 测试的公共件在 `tests/sandbox_support.py`，只碰带 `agentplatform.test=x1` 标签的容器；
  - `tests/sandbox_image/` 是一个最小的测试镜像，ENTRYPOINT 是假运行器，只为测容器管理。

### 17.2 运行器与运行镜像（`executor/runner/`、`executor/images/python313/`）

- **协议里新增的**（`runner/protocol.py`）：
  - `SOURCE_MAX_BYTES`；
  - 退出码 `EXIT_FRAME=0`、`EXIT_IDLE=10`、`EXIT_BAD_REQUEST=11`、`EXIT_SETUP_FAILED=12`；
  - `env_name_allowed()`；
  - 保留的环境变量名多了 `GLIBC_TUNABLES`，保留的前缀多了 `LD_`。这两类和 `PYTHON*` 一样，在子进程启动时就会改变解释器或动态链接器的行为。
- **入口**：`ENTRYPOINT ["/usr/local/bin/python3.13", "-I", "-B", "-m", "runner.runner"]`，`USER 65534:65534`，`WORKDIR /workspace`，Cmd 为空。运行器的文件是 0444，目录是 0555，字节码在构建镜像时编好。
- **子进程的环境**：只有基础变量、`HOME`、`TMPDIR`，加上请求里的 `env`；运行器自己的环境不往下传。
- **traceback**：只留用户代码的帧；栈上一帧用户代码都没有时，一帧也不留。
- **镜像**：
  - 基础镜像 `python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534`，Debian 13，Python 3.13.18；
  - 预装的库只装 wheel，用 `--require-hashes` 校验哈希：httpx 0.29.0、requests 2.34.2、python-dateutil 4.0.0、pyyaml 6.0.5、numpy 2.5.5、pandas 3.1.2，以及它们的依赖，版本见 `requirements.lock`；
  - 构建上下文用镜像旁边的白名单 `Dockerfile.dockerignore`；
  - 镜像 276 MB。`perl-base` 是 Debian 的必需包，删不掉，但 exec 被 seccomp 拦了，跑不起来；
  - 256 MB 的内存档下（AS 上限是 80%），numpy 和 pandas 能导入、能运行；
  - 构建命令：`docker build -f executor/images/python313/Dockerfile -t agent-platform/sandbox-python313:dev executor`，要 BuildKit。
- **测试**：
  - 单元测试在哪都能跑；
  - `linux` 测试在测试进程里直接调 `runner.execute()`，子进程照样由 asyncio 起。要 fork 的几个测试先数当前 uid 的任务数，余量不够就跳过；
  - `sandbox` 测试走 aiodocker 的 Engine API，按 runc、runsc 各参数化一份，runsc 那一份带 `gvisor` 标记。
- **已知的限制**：
  - **runc 下 RLIMIT_NPROC 按 uid 全机共用**：所有以 65534 运行的沙箱共用这 64 个名额。开发模式下并发高时，用户代码起进程或线程可能因为名额被别的执行占了而失败，报 `RESOURCE_LIMIT`。生产用 runsc，每个沙箱有自己的内核，不受影响。M3.1 先不改，开发环境碰到时再让 executor 在 runc 下不设 NPROC，只靠每个容器的 `PidsLimit`；
  - **`/dev/shm` 不受 RLIMIT_AS 约束**：它（`IpcMode=private`，默认 64 MiB）和 `/workspace` 都计入 cgroup 的内存，但不计入 RLIMIT_AS，极端情况下 cgroup 的 OOM 会先到。子进程被 SIGKILL 时运行器记 `MEMORY_LIMIT`；运行器自己被杀就没有帧，executor 看到 OOMKilled 也记 `MEMORY_LIMIT`。以后可以再设 `ShmSize`；
  - **gVisor 下还没验证**：RLIMIT_NPROC 是否生效、`/proc` 是否遵守 dumpable，以 CI 的结果为准。

### 17.3 平台侧（`app/toolhub/executor/`、`execution/code_calls.py`、代码节点）

- **客户端**：
  - 应用级的 `httpx.AsyncClient`，第一次执行时才建；直连，不读代理环境变量，不跟随重定向；
  - 不复用连接：一次执行一条连接，最多 100 条。连接断开就是 executor 杀容器的信号，不复用也就不会遇到空闲连接被对方关掉、分不清代码跑没跑的情况；
  - 超时：建连、写请求、等连接都取 `EXECUTOR_CONNECT_TIMEOUT_MS`（100–60000）；读取取 `timeout_ms` 加 5 秒；响应最多读 4 MiB；
  - 只有 https 时才建 TLS 上下文。证书第一次执行时才读，读不了按 `INTERNAL_ERROR` 记；
  - 日志字段是 `idempotency_key`、`run_id`、`error_code`、`cause`，不记地址、源码、参数和输出。不用 `request_id` 这个名字，免得和 HTTP 请求的 `request_id` 混淆。
- **没拿到响应时的错误码**（`executor/errors.py`）：
  - `SANDBOX_ERROR`，可重试：建连失败、建连超时、等连接超时、请求没写完、408（请求体没有按时传完）、503。TLS 证书校验失败也算建连失败；
  - `TIMEOUT`：请求发出后读超时；
  - `RESOURCE_LIMIT`：413；
  - 平台侧新增的 `EXECUTOR_ERROR`，不可重试，运行错误码是 `INTERNAL_ERROR`。用于：请求发出后连接断了（代码可能已经跑过）、其余 4xx 和 5xx、响应解不开、`status` 未指定、响应超过 4 MiB、成功但输出不是 JSON 对象（含 NaN、Infinity）；
  - executor 返回失败但 `error_code` 为空：按 `RUNNER_ERROR`。
- **不发请求就返回**：
  - 剩余时间不到 1 ms：按 `TIMEOUT`；
  - 输入转不成 JSON：`EXECUTOR_ERROR`；
  - 请求序列化后超过 1 MiB：`RESOURCE_LIMIT`，说明「代码和输入合计超过 1 MiB」。
- **请求**：代码节点的 `config_json` 是空字节，executor 按 `{}` 处理。`arguments_json` 总是对象，没有输入时是 `{}`，序列化时 `ensure_ascii=False`、`allow_nan=False`。
- **耗时**：拿到响应时用 executor 的 `duration_ms`，否则用平台量的时间。
- **启动校验**（`app/core/config.py`）：
  - `EXECUTOR_BASE_URL` 只能是 `http(s)://主机[:端口]`，不带用户名密码、路径和查询串；证书和私钥要么都配，要么都不配；
  - staging、prod 必须是 https，必须配证书和私钥；
  - 报错不回显配置值；不检查证书文件在不在，同 `TOOLHUB_CA_BUNDLE`。
- **平台出口拒绝 executor**（`toolhub/execution/egress.py`）：
  - 按主机名：放在静态检查里，所以发布时的检查和 MCP 注册也会拒；不论端口，大小写、末尾的点、IPv4 映射写法规范化以后再比；
  - 按 IP：放在运行时的检查里，executor 的主机名用同一份解析缓存来解析；解析不到时只比主机名；
  - 拒绝原因记 `host`，说明「不能访问平台内部的服务」；
  - 发布时不解析域名：executor 配的是域名、节点里写它的 IP 时，发布能过，运行时拦下；
  - 知识库的网页抓取、模型供应商的地址走 core 的 `http_safety`，不经这道检查。它们靠三层兜底：内网段默认拒绝；平台出口代理的拒绝名单，`deploy/egress/whitelist.conf` 写明要单独拒绝 executor 的地址；executor 的 mTLS。
- **代码节点的运行**：
  - 输出值为 null 算类型一致，同变量池的规则；
  - 缺键的说明是「返回值里没有 X（应为 T）」，类型不对的是「返回值里的 X 应为 T」；
  - `file`、`array[file]` 运行时一律不收，防止伪造的文件对象；
  - `status` 是 timeout 时一律记 `CODE_TIMEOUT`；不认识的错误码记 `INTERNAL_ERROR`；
  - 错误说明用 executor 给的，最多 2000 个字符；没给时用各错误码的默认说明，措辞和前端的错误码文案一致；
  - 成功、失败都写 `detail.code`。executor 截过，或者平台截到 8 KiB，`*_truncated` 都为真。
- **输入名的保留名**：只用 `keyword.kwlist`，不含软关键字，和前端一致。
- **以后再补**：嵌套超过 32 层的输入，executor 回 422，平台现在记成 `INTERNAL_ERROR`，没有提前检查。

### 17.4 后台页面（`workflow/nodes/code/`、`views/agents/debug/`）

- **入口**：图标 `Cpu`，放在节点库「转换」组的末尾；前端的 `CURRENT_MILESTONE` 改为 M3。
- **输出推导**：取名字不为空的声明，类型用声明的类型，缺了按 `string`。重名、文件类型、保留名照样列出，问题由校验来报，和样例的 README 一致。
- **就地检查**：只查名字。
  - 输入名是 Python 3.13 的硬关键字（`keyword.kwlist` 里的 32 个小写项），标「保留名」；
  - 软关键字 `match`、`case`、`type`、`_` 是合法的参数名，放行；`True`、`False`、`None` 本来就过不了名字的输入掩码；
  - 输出名是 `error_code`、`error_message`，标「保留名」；
  - 重名标「重名」；
  - 代码为空、取值没填、文件类型由后端报，落在对应字段下。
- **增删行**：
  - 新输入名取 `arg{n}`，新输出名取 `result{n}`，n 是最小的没被占用的数；
  - 新输入的取值为空，新输出的类型是 `string`；
  - 输入、输出各 0–20 行，满了「添加」变灰；空态「暂无输入」「暂无输出」。
- **输入的取值**：用 `ValueOrRefInput`，不限类型。常量默认按文本填，可以引用任意类型的变量。
- **超时**：按秒显示，1–300，存成 `Math.round(秒 × 1000)` 毫秒；清空回到 30 秒。
- **编辑器**（`nodes/code/CodeEditor.vue`）：
  - CodeMirror 6 加 Python 模式，带行号、撤销、括号匹配、自动缩进；
  - Tab 缩进 4 个空格，按 Esc 再按 Tab 离开编辑器；
  - 超过 65536 字的改动不接受；不做补全，不查语法；
  - 右上角「放大」打开全屏弹窗，编辑同一个值；只读时弹窗里也只读；
  - M3.2 函数工具要复用时，挪到公共位置，再加 JSON 模式。
- **卡片**：「Python」，不认识的语言显示原值；下面是非空的输出名。
- **步骤详情**：
  - 代码节点的步骤展开时取一次详情；
  - stdout、stderr 是上下两块等宽字体，放在输出之后；空的不显示，截断的标「已截断」；
  - traceback 放在错误之后；
  - `elapsed_ms` 不单独显示，步骤行已经有耗时。

### 17.5 集成时的验证和遗留

- **真实镜像**：用 `agent-platform/sandbox-python313:dev` 在 runc 下跑了全部 `sandbox` 测试，X1 的和 X2 的都跑。X1 的测试原本用假运行器的镜像，换成真运行器也都通过，所以 CI 只需要构建这一个镜像。
- **端到端**：平台的 `CodeRunner` 和 `ExecutorClient`，连一个从源码起的 executor（runc 开发模式），再进真的沙箱。五种情况都符合 8.4 和 5.7：
  - 正常返回；
  - 代码抛异常：`CODE_ERROR`，带 traceback；
  - 超时：`TIMEOUT`，进程组被杀；
  - 用 numpy、pandas；
  - 返回值不是对象：`OUTPUT_INVALID`。

  executor 优雅停机后，预热的容器全部删掉。
- **要人来改的受保护文件**：
  - CI 的两处改动见附录 B；
  - `scripts/hooks/check_code_shape.py` 的 `SCAN_ROOTS` 要加上 `executor/runner`，现在钩子、pre-commit、CI 都查不到运行器的代码形状。集成时用同一套规则手动查过，0 处问题；
  - `check_code_shape.py --all` 在 Windows 上起不来：所有文件的路径拼成一条命令行交给 ruff，超过了 Windows 的长度上限。CI 在 Linux 上不受影响。集成时用它的函数分批查过，没有超出基线的。
- **以后再补**：
  - 运行器退出码 12（隔离设不起来）现在记 `RUNNER_ERROR`，可以改成 `ISOLATION_UNAVAILABLE`；
  - executor 和运行器的测试标签值是 `x1`、`x2`，可以统一改名。

## 18 M3.2 实现时定下的细节

### 18.1 契约骨架（主控）

- **出口代理的位置**：
  - 放在 `executor/app/egress_proxy/`，不是第 14 节写的 `executor/egress/`。代码形状的扫描范围、`mypy app runner`、CI 都已覆盖 `executor/app`，不用另加检查目标。
  - 仍是独立进程：`python -m app.egress_proxy`，以 egress 用户运行，只导入本包和标准库。
  - 和 executor 之间的约定在 `protocol.py`：
    - 控制命令 register、revoke、ping：一个连接一条，executor 写一行 JSON，代理回一行 `{ok, error?}` 后关掉连接；
    - 同一个 execution_id 再登记就整份替换；
    - 代理变量写成 `http://exec:<令牌>@127.0.0.1:3128`；
    - 控制命令的总时限 2 秒，限额也是这里的常量。
- **proto**：`ExecuteResponse` 加 `string error_type = 10`，CODE_ERROR 时是用户代码抛出的异常类名。平台给模型的「函数出错：<异常类型>：<消息>」靠它拼，不用去解析 traceback。
- **表**（迁移 0012）：
  - `installed_tool` 另加 `required_config`（jsonb 数组），存当前版本里必填的配置项，发布、回滚时一起改。判断能不能调用时只看工具和绑定两行，不用再查版本。
  - 两张新表放在 `app/toolhub/function_tables.py`，因为再放进 `tables.py` 就超过 500 行。
  - `current_version_id` 不设外键：版本表已经引用工具表，再反过来引用就成环。版本是否属于这个工具，由服务层保证。
  - `installed_tool` 的约束按 type 分开：
    - MCP 的凭据规则和 per_binding 规则只对 MCP 生效；
    - `function_tool` 管函数工具的列：没有地址、认证、同步；per_binding 时工具上没有配置值；没发布过就没有必填项；
    - `mcp_function_columns` 规定 MCP 工具上这几列为空；
    - `secret_hint` 与 `secret_hints` 成对出现的约束，两张表都适用。
  - 新加的 NOT NULL 列先带默认值补齐已有的行，再去掉默认值，和 ORM 保持一致。
  - 降级时先删函数工具的绑定、授权行和工具本身。
- **能不能调用**：
  - `function_rules.function_issue` 接在 `binding_issue` 里。函数工具不看「per_binding 缺自带凭据」那一条，因为 per_binding 的函数工具可能根本没有密钥项。
  - 换成两条：
    - 发布过。没发布过的工具没有操作，按 TOOL_OPERATION_NOT_FOUND 处理；
    - 必填的配置都有值。没有时报新问题码 FUNCTION_CONFIG_MISSING，线上运行报 TOOL_UNAVAILABLE。
  - 必填项是写在 `required` 里、又没有 `default` 的项。
- **密钥配置的明文**：`{配置项名: 值}` 的紧凑 JSON，AAD 同 MCP 的凭据。提示每项一个，规则用 MCP 同一个 `mask_secret`。
- **接口**（10.7 之外定下的）：
  - 409 `TOOL_TYPE_MISMATCH`：在 MCP 工具上调函数工具的接口，或者在函数工具上调换连接、同步。
  - 新增三个 400：
    - `FUNCTION_ANALYZE_FAILED`：代码导入时就出错；
    - `FUNCTION_ARGUMENTS_INVALID`：试运行的参数不合规；
    - `FUNCTION_CONFIG_INVALID`：配置值不合 config_schema。
  - 400 带的 `issues` 每项是 `{path, message}`，path 是相对请求体的 JSON Pointer。
  - 发布：
    - 返回 200 和新版本，If-Match 带草稿的 etag；
    - 草稿和当前版本完全相同时不建新版本，原样返回当前版本，所以重试不会多出版本。
  - 版本列表是 CursorPage，新的在前。
  - 草稿和工具各有一个 etag：改草稿、发布带草稿的，改配置带工具的。
- **执行接口**：
  - `execution/function_runs.py` 的 `FunctionExecutor`（run、analyze），由调用、试运行、analyze、发布共用。
  - 实现 `FunctionRunner` 和 run_code 共用一个 executor 客户端，挂在 `app.state.toolhub_functions`，后台经 `AdminContext.functions` 取用。
- **脱敏的样例**：
  - 在 `docs/api/executor-fixtures/`，规则写在那里的 README。两边各自实现，照同一组样例测。
  - 第 7 节没写死的几处这样定：
    - 变体对每个值本身、以及 `str.splitlines()` 切出的每一行分别生成；
    - URL 编码用 `quote`、`quote_plus` 的默认参数；
    - base64 另带一份整段编码；
    - 首尾相接的命中也合成一段；
    - JSON 里两个键脱敏后相同的，后出现的覆盖先出现的；
    - 数字不处理。
- **分组**：M3.2 拆成五组。
  - X3 出口代理；
  - X4 executor 接线：客户端、代理变量、运行器里的转发、第一道脱敏；
  - P2 函数工具的后台管理；
  - P3 函数工具的调用：执行器、调用链路、第二道脱敏；
  - F2 页面。

### 18.2 沙箱出口代理（`executor/app/egress_proxy/`）

- **模块**：
  - `policy.py`：主机名、域名、拒绝名单，都是纯函数；
  - `request.py`：请求头；
  - `registry.py`：授权、隧道和限额；
  - `relay.py`：转发；
  - `proxy.py`：沙箱 socket 的处理；
  - `control.py`、`config.py`、`logs.py`、`server.py`、`__main__.py`。
- **一个请求的处理顺序**：
  1. 读请求头：最长 8 KiB，10 秒没读完回 408。有折行或坏的头字段回 400；`Proxy-Authorization` 出现两次的，按没带处理。
  2. 方法、端口不对，回 403。
  3. 主机名不是 ASCII 的回 400。6.2 写的是「转 punycode」，实际由客户端库先转好，代理只比 ASCII 形式。
  4. IP 字面量回 403。
  5. 认证不过回 407。
  6. 域名不匹配回 403。
  7. 解析一次。按绝对名 `host.` 解析，不走搜索域；有一个地址落在拒绝名单里就整个回 403。
  8. 按顺序连校验过的地址，带 `AI_NUMERICHOST`，不再解析。解析不出或者全连不上，回 502。
  9. 回 200，然后原样转发；单向 EOF 时半关闭。
- **拒绝名单**：
  - 判定按这个顺序：固定网段、`EGRESS_EXTRA_DENY_CIDRS`、内嵌的 IPv4、「不是全局地址」。
  - 固定网段在 6.2 之外另加两项，都是因为 Python 3.13 把其中的地址算作全局地址：
    - 整个 `::/8`，`::a00:1` 就在里面；
    - 显式写上 `64:ff9b::/96`。
  - IPv4 映射、NAT64、IPv4 兼容、6to4、Teredo 地址，都取出内嵌的 IPv4 再查一遍。
  - 测试里，每个固定网段的首尾地址都要被拒绝，0.0.0.0 和 :: 就在其中。
- **登记的约束**，6.2 之外另加：
  - 授权最长 3600 秒（`GRANT_TTL_MAX_SECONDS`）。executor 最长 1800 + 3 + 30 秒，在这以内；`max_timeout_ms` 调到接近 3600 秒时，这个上限要一起调。
  - 同时有效的授权最多 1024 份。
  - 一个令牌哈希只能登记给一个执行。
  - 命令里的字段必须恰好是约定的那几个。
  - `execution_id` 要匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`。
  - `domains` 1 到 20 个，重复的去掉。
  - `expires_at` 是有限数字，不能是布尔值。
- **进程**：
  - 收到 SIGTERM：停止接新连接，关掉在途隧道，删掉两个 socket，退出码 0。配置错退出码 2，启动失败退出码 1。
  - socket 的路径上已有文件时，是 socket 就先删掉，不是 socket 就拒绝启动，文件不动。
  - 内核已经接受、asyncio 还没建出传输的连接，`stop()` 关不到，要等进程退出才断。
- **日志**：每条隧道结束时记一行。字段是 execution_id、host、port、bytes_up、bytes_down、duration_ms、result，分文本和 JSON 两种格式。
- **部署**：
  - executor 镜像里加了系统用户 egress。`/run/agent-egress` 的权限是 2750，属主 egress、属组 executor，设了 setgid。
  - 开发环境的 compose 新增服务 `sandbox-egress`：
    - profile executor，只读根文件系统，去掉全部 capability，no-new-privileges；
    - 健康检查是 ping control.sock；
    - 和 executor 共用命名卷 `agent-platform-dev-egress-sockets`，executor 等它健康后再起。
  - 生产的 unit、tmpfiles、`EGRESS_EXTRA_DENY_CIDRS` 该写哪些地址，见 `deploy/README.md`。
- **开发环境挂 sandbox.sock**：
  - `spec.py` 用 `Binds` 按 Docker 主机上的路径挂。compose 里的 executor 本身跑在容器里，默认路径在 Docker 主机上不存在，Docker 会建一个空目录挂进去，出网就连不上。
  - 所以 compose 把 `EXECUTOR_EGRESS_SANDBOX_SOCKET` 设成这个卷在 Docker 主机上的路径。
  - 更干净的做法是改用 `Mounts`：type 为 volume，带 `VolumeOptions.Subpath`。这要 Docker 26 以上，留到以后。

### 18.3 executor 的出网接线和第一道脱敏（`executor/app/`、`executor/runner/`）

- **运行器协议**：
  - `RunnerRequest` 加两个字段：
    - `redact`：脱敏名单，缺省为空；
    - `egress`：是否起转发，缺省为假。
  - 子进程的 `ChildJob` 也带 `redact`。
  - 新常量：`EGRESS_SOCKET_PATH`、`PROXY_HOST`、`PROXY_PORT`；`ERROR_TYPE_MAX_CHARS` 为 200。
- **代理变量**：
  - 只有声明了域名的执行才加。HTTPS_PROXY、HTTP_PROXY 各有大小写两个，四个都写成 `http://exec:<令牌>@127.0.0.1:3128`；NO_PROXY、no_proxy 置空。
  - 令牌只在 stdin 那一行里，同时进脱敏名单。
  - 请求大小按不带令牌的那一行算，出网的执行另外预留 `EGRESS_ENV_RESERVE_BYTES`。密钥值在 `redact` 和 `env` 里各有一份，都算进大小。
- **授权**：
  - 在取容器之前登记。有效期是截止时刻加 `KILL_GRACE`，再加 30 秒（`ACQUIRE_ALLOWANCE_S`），留给冷启动取容器。
  - 成功、失败、超时、取消，都在 finally 里撤销。撤销放进 shield 的后台任务；撤销失败只记日志，响应照旧。
- **代理可不可用**：
  - `available` 取最近一次 ping 的结果。启动时 ping 一次，每分钟维护时再 ping 一次。
  - 不可用时，声明了域名的执行直接报 SANDBOX_ERROR，不去试登记，也不起容器。
  - 以下情况用 `UnavailableEgress`：关了出网（`EXECUTOR_EGRESS_ENABLED`）、用的是 fake 驱动、平台没有 AF_UNIX。
- **代理重启**：
  - 每次 ping 成功后记下 control.sock 的 `(st_dev, st_ino, st_ctime_ns)`，变了就把 `generation` 加一。带上 ctime，是因为删掉重建后 inode 号可能被复用。
  - 维护时发现 `generation` 变了，就换掉空闲的出网沙箱，正在跑的不动。
  - 只看 control.sock 不看 sandbox.sock：开发环境里后者写的是 Docker 主机上的路径。
- **域名规则**：`validation.domain_allowed` 直接调用代理的 `pattern_allowed`，executor 和代理用同一个判定。backend 的 `admin/function_domains.py` 是照抄的一份。
- **转发**（`runner/forward.py`）：
  - 只在出网的执行里起，在运行器进程里监听 127.0.0.1:3128。
  - 每个 TCP 连接新开一条到 `/run/egress.sock` 的连接，原样双向转发，最多 32 条，不解析域名。
  - 用户代码结束后，关掉监听和在途的连接。端口被占用时报 SetupError。
- **第一道脱敏**：
  - 实现在 `runner/redact.py`，只用标准库，运行器和 app 共用。`app/redact.py` 组名单：全部密钥值加出网令牌。
  - 运行器里先脱敏、后截断：
    - stdout、stderr 比上限多留「最长变体」那么多字节，脱敏后再截到 64 KiB；
    - 截断处跨着的命中整段换掉；
    - 错误的类型、信息、traceback 也是先脱敏后截断。
  - app 返回前对整个响应再过一遍：输出（含键）、错误信息、traceback、stdout、stderr、analyze 的结果。
  - 8 个字符的变体换成 11 字节的标记，所以输出可能比原来略长。
- **error_type**：CODE_ERROR 时取结果帧里 `error.type`，别的错误留空。
- **部署要设的**：
  - `EXECUTOR_EGRESS_ENABLED`；
  - `EXECUTOR_EGRESS_CONTROL_SOCKET`：executor 自己看得到的路径；
  - `EXECUTOR_EGRESS_SANDBOX_SOCKET`：Docker 守护进程那边看到的路径。

### 18.4 函数工具的后台管理（`app/toolhub/admin/function_*.py`、`repo/functions.py`）

- **文件**：
  - 按职责拆成这几个：`function_tools`（公共件）、`function_views`、`function_schema`（可移植子集、config_schema）、`function_domains`、`function_analysis`（analyze 和签名核对）、`function_values`（配置值和密钥）、`function_drafts`（新建和草稿）、`function_publish`（发布、版本、回滚）、`function_trial`、`function_config`、`binding_function_config`；
  - `functions_service.py` 只做重新导出。
- **新建**：
  - 审计沿用 MCP 实际在用的 `toolhub.tool.register`，摘要里 type 是 function。10.8 写的 `toolhub.tool.create` 其实是 MCP 新建的幂等作用域；函数工具的幂等作用域是 `toolhub.function.create`。
  - 给全员的「使用」授权经 `ctx.iam.upsert_resource_grant` 写，和 MCP 的写法效果一样。
- **发布**：
  - 先判断草稿和当前版本是否相同，再 analyze，所以重试不需要执行服务。
  - 库里草稿的域名原样校验、不再规范化，因为版本是原样复制草稿的。
  - 操作行的 approved_by、approved_at 取这个版本的发布人和发布时间，回滚时也一样。
- **自己定的几条**：
  - MCP 工具的绑定带 config 或 secrets：400 CREDENTIAL_KIND_MISMATCH。
  - 工具级配置和绑定上的配置，保存时不要求必填项都填，缺的列在 `missing` 里，调用时由 FUNCTION_CONFIG_MISSING 挡住。
  - secrets 里给 null，能清掉 schema 里已经没有的旧项。
  - 停用、吊销的工具也能试运行；analyze 不记审计。
  - 默认值是 None 的参数，生成的 schema 里不写 default。
  - 一次最多返回 20 条 issues。
- **两份抄来的规则**，出处写在注释里，原处改了要跟着改：
  - 域名规则抄自 `egress_proxy/policy.py`；
  - 沙箱保留的变量名抄自 `runner/protocol.py`。
- **凭据归属的切换**：
  - 「auth_kind 为 none 不能设成 per_binding」只对 MCP 工具生效。
  - 切成 per_binding 时清掉工具上的配置和密钥；切回 shared 时清掉各绑定上的配置和密钥。`clear_binding_credentials` 也清 config_override 和 secret_hints。
  - 启用工具时，只有 MCP 工具设 next_sync_at。
- **函数工具的操作**：不走复核和改开关，`review.py` 报 409 TOOL_TYPE_MISMATCH。这两处一改，下次发布或回滚就会被覆盖：副作用在草稿里改，要停用就停用工具。
- **接口**：
  - 函数工具上调换连接、同步：409 TOOL_TYPE_MISMATCH。
  - 绑定的新建和修改另有两个 400：FUNCTION_CONFIG_INVALID、SECRET_TOO_SHORT。前者带 issues，路径如 `/config_override/config/<名>`、`/config_override/secrets/<名>`。
  - 列表项 `ToolListItem` 不带 `function`，详情和各写接口返回的 `ToolOut` 带。

### 18.5 函数工具的调用（`execution/function_runs.py`、`function_calls.py`、`executor/redact.py`）

- **分派**：
  - `calls.py` 的 `_attempt` 按 `tool.type` 分派，函数工具交给 `FunctionCalls`。
  - 两边共用的件挪进了 `call_effects.py`：`AcceptedCall`、`Stop`、`failure_result`、截止时刻和取消的常量。不挪的话 `calls.py` 和 `function_calls.py` 会互相导入。
- **取数**：
  - 每次调用都按 `(tool_id, current_version_id)` 取版本，只取要用的列，不缓存。取不到报 `TOOL_UNAVAILABLE`。
  - 配置只传 config_schema 里的非密钥项，没填的项有 default 就补上。合成的函数 `function_config` 试运行也用。
  - 密钥只取标了 `x-secret` 的项。schema 里没有密钥项时不解密。
- **参数和超时**：
  - 参数里有转不成 JSON 的值（NaN、孤立的代理字符），在取版本之前就报 `TOOL_ARGUMENTS_INVALID`，交回模型改。
  - 超时取 `min(timeout_ms, 剩余时间)`。不到 1 ms 时，按运行的剩余时间用完处理。
- **结果**：
  - 先脱敏，再按 output_schema 校验，所以问题说明里带出的键也是脱敏过的。`error_type` 也脱敏。
  - executor 回了成功，输出却不是对象、解不开：按违反协议处理，报 `EXECUTOR_ERROR`，stdout、stderr 照常带回。运行器保证成功时输出是对象。
  - 超时的说明是「调用超时，函数可能已经运行过」。
  - 「执行服务暂时不可用」「执行服务没有返回结果」：写进 `last_call_error` 时带上 executor 的错误码，如「执行服务暂时不可用，函数没有运行（SANDBOX_ERROR）」，交给模型的不带。executor 给的具体原因（已脱敏）记进日志 `toolhub.call.executor_failed`。
- **熔断**：计入的错误码在 `limits.EXECUTOR_BREAKER_FAILURES`，是 `SANDBOX_*` 和 `TIMEOUT`，连不上也映射成 `SANDBOX_ERROR` 计入。
- **指标**：
  - `ap_tool_executions_total` 区分 `tool_type`，函数工具记 `function`。
  - 另记两项：`ap_toolhub_executor_duration_seconds{tool_id,status}`；`ap_toolhub_executor_errors_total{tool_id,error_code}`，不认识的错误码记成 `OTHER`。
  - 只在调用链路里记，试运行和代码节点不记。
- **analyze**：
  - 请求里不带配置、密钥、域名，内存 256。
  - executor 回了成功却没带 analysis 时，报 `EXECUTOR_ERROR`。

### 18.6 后台页面（`views/tools/function/`、`components/code/`）

- **编辑器共用**：
  - 代码节点的 CodeMirror 编辑器挪到 `components/code/`，代码节点和函数工具共用。
  - 能选语言（Python、JSON），能按 JSON Pointer 在编辑器里标出问题：画波浪线，悬停看说明。
  - 编辑器还在用 `workflow/controls/templateExtensions` 里的辅助函数，以后可以挪到 components 下。
- **接口**：
  - 函数工具的十个接口在 `api/toolFunctions.ts`，带 issues 的几个走 `requestWithMeta`，用 `schemaIssues(error)` 取出 issues。
  - 绑定的新建和修改也改走 `requestWithMeta`。配置不合规时，issues 按路径标到绑定弹窗里对应的配置项上。
- **发布弹窗**：
  - 标题就是「发布」，不带版本号，因为发布前不知道下一个号。
  - 草稿和当前版本相同时不能发布。
- **新建绑定**：
  - 先建好，再接着编辑配置。可用工具的列表项 `ToolUsableItem` 不带 config_schema，新建时没法填配置。
  - 建好后 `function_config.missing` 不为空，弹窗就留着，转成编辑。
- **试运行的配置**：
  - 逐项覆盖：表单先填好工具上的值，只发非空的项；密钥只发这一次填了的。
  - 后端的规则是「config 整份替换这一次，secrets 逐项覆盖」，所以前端要发完整的非空配置。
- **其他**：
  - 版本列表的 `created_by` 只有用户 id，名字用 `useUserNames` 查。
  - 审计目录加了 `toolhub.function.*` 五个动作。
  - 「放大」的文案挪到 `common.expand`。

### 18.7 集成验证和遗留

- **出网的端到端**（`executor/tests/test_sandbox_egress_proxy.py`，标 sandbox）：
  - 链路是：沙箱里的用户代码 → 运行器里的转发 → `/run/egress.sock` → 真的出口代理 → 测试上游。
  - executor 用真的 `SocketEgress`，经 control.sock 登记和撤销授权，所以 X4 的客户端和 X3 的控制协议是接在一起测的。
  - 代理在测试进程里起，注入解析器、地址策略和连接器：测试域名解析成文档地址，再接到本机的回显服务。不连任何外部主机。
  - 用户代码带这次的令牌，对授权的域名发 CONNECT，拿到 200，回显也对得上。对没授权的域名回 403，令牌不对回 407。
  - 执行结束时授权已经撤销，代理的日志和响应里都没有令牌。
  - 在 runc 下连跑四遍都通过。
- **沙箱测试**：用重新构建的运行镜像，在 runc 下跑了全部 `sandbox` 测试，X1、X2、X4 的都在内。gVisor 那几条因为本机没注册 runsc 而跳过。
- **全量**：
  - backend：ruff、mypy（611 个文件）、依赖方向契约（13 条都守住），unit、security、contract 测试 5380 个通过；
  - 集成测试 711 个通过；
  - frontend：lint、格式、类型检查、构建都过，测试 2509 个通过；
  - executor：Windows 上 723 个通过，要 Linux 的跳过；Linux 容器里 838 个通过。
- **遗留**：
  - executor 预热池的 `egress_enabled` 在构造时就定了。启动时代理不可用、之后才恢复的，不会再预热出网池，冷启动照常。
  - `spec.py` 用 `Binds` 挂 socket，源路径不存在时 Docker 会建一个同名目录。可以改用 `Mounts`，type 为 bind 或 volume。
  - gVisor 和 runsc-egress 没在本机验过，runc 下验过。CI 装 runsc 的步骤见附录 B，要人改 workflow。
  - 代码节点（run_code）没记 executor 的耗时和错误码，10.8 只要求函数工具记。
  - 给全员「使用」授权有两种写法（`resources.grant_everyone_use` 走会话，函数工具用 `ctx.iam.upsert_resource_grant`），可以统一。
  - `ToolUsableItem` 补上 config_schema 以后，新建绑定时就能直接填配置。
  - 版本列表可以直接返回发布人的名字。
  - 第 17.5 节 M3.1 的遗留还在。

## 附录 A 参考资料

- **gVisor**：
  - 安全模型：https://gvisor.dev/docs/architecture_guide/security/
  - 网络：https://gvisor.dev/docs/user_guide/networking/
  - 平台（systrap、KVM）：https://gvisor.dev/docs/architecture_guide/platforms/
  - 安装：https://gvisor.dev/docs/user_guide/install/
  - FAQ：https://gvisor.dev/docs/user_guide/FAQ/
  - 维护者拒绝跨执行复用 Sentry：https://github.com/google/gvisor/pull/12810
  - 2026 年的逃逸：
    - https://xint.io/blog/4-vulnerabilities-that-enabled-a-gvisor-escape
    - https://cveawg.mitre.org/api/cve/CVE-2026-96812
    - https://labs.cloudsecurityalliance.org/research/csa-research-note-gvisor-sandbox-escape-agent-isolation-2026/
- **Docker**：
  - internal 网络的 DNS 外传（CVE-2024-29018）：https://github.com/moby/moby/security/advisories/GHSA-mq39-4gv4-mvpx
  - Docker Desktop 里用 runsc 的社区做法：https://dev.to/rimelek/using-gvisors-container-runtime-in-docker-desktop-374m
  - aiodocker：https://github.com/aio-libs/aiodocker/blob/main/CHANGES.rst
- **出网**：
  - Smokescreen：https://github.com/stripe/smokescreen/blob/v1.0.1/pkg/smokescreen/smokescreen.go
  - Smokescreen 的地址策略：https://github.com/stripe/smokescreen/blob/v1.0.1/pkg/smokescreen/ip_policy.go
  - Anthropic sandbox-runtime（断网加 Unix socket 代理）：https://github.com/anthropic-experimental/sandbox-runtime
- **同类产品的代码节点**：
  - Dify：https://docs.dify.ai/en/use-dify/nodes/code
  - n8n：https://docs.n8n.io/code/code-node/ 、https://docs.n8n.io/hosting/configuration/task-runners
  - FastGPT：https://doc.fastgpt.io/guide/build/workflow/nodes/sandbox-v2
  - Coze Studio：https://raw.githubusercontent.com/coze-dev/coze-studio/main/backend/domain/workflow/internal/nodes/code/code.go
  - Langflow 的沙箱后端：https://docs.langflow.org/next/sandbox-backends
- **工具 schema**：
  - OpenAI 结构化输出：https://developers.openai.com/api/docs/guides/structured-outputs.md
  - Anthropic strict tool use：https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use
- **脱敏**：
  - GitHub Actions 的掩码实现：https://github.com/actions/runner/blob/main/src/Sdk/DTLogging/Logging/SecretMasker.cs
  - tj-actions 事件（双重 base64 绕过掩码）：https://snyk.io/blog/reconstructing-tj-actions-changed-files-github-actions-compromise

## 附录 B CI 里装 runsc 的步骤

两处改动都在 GitHub Actions 的工作流文件里，由你来加。

1. 现有的 executor job：类型检查从 `uv run mypy app` 改成 `uv run mypy app runner`，`runner/` 也要查。
2. 新加一个 job，跑 `sandbox` 和 `gvisor` 两类测试。
   - 运行镜像经 `EXECUTOR_TEST_RUNTIME_IMAGE` 交给测试，见 `executor/tests/conftest.py`；
   - 日期和生产钉同一个；
   - 下载的文件名按 gVisor 安装页现在的写法，落地时再核对一次。

```yaml
sandbox-tests:
  name: Executor sandbox (gVisor)
  runs-on: ubuntu-24.04
  defaults:
    run:
      working-directory: executor
  steps:
    - uses: actions/checkout@v4
    - uses: astral-sh/setup-uv@v5
      with:
        enable-cache: true
        cache-dependency-glob: "executor/uv.lock"
    - name: Install dependencies
      run: uv sync --frozen
    - name: Install gVisor
      env:
        GVISOR_DATE: "20261130"   # 与生产钉同一个发布日期
      run: |
        set -euo pipefail
        cd "$RUNNER_TEMP"
        URL="https://storage.googleapis.com/gvisor/releases/release/${GVISOR_DATE}/$(uname -m)"
        wget -q "${URL}/runsc" "${URL}/runsc.sha512"
        sha512sum -c runsc.sha512
        chmod a+rx runsc && sudo mv runsc /usr/local/bin/
        sudo /usr/local/bin/runsc install --runtime runsc -- --platform=systrap --network=none
        sudo /usr/local/bin/runsc install --runtime runsc-egress -- --platform=systrap --network=none --host-uds=open
        sudo systemctl reload docker
        runsc --version
        docker run --rm --runtime=runsc hello-world
    - name: Build sandbox image
      run: docker build -t agent-platform/sandbox-python313:ci -f images/python313/Dockerfile .
    - name: Sandbox tests
      env:
        EXECUTOR_TEST_RUNTIME_IMAGE: agent-platform/sandbox-python313:ci
      run: uv run pytest -m "sandbox or gvisor"
```

