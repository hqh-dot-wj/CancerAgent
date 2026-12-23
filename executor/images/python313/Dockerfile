# syntax=docker/dockerfile:1.7
# 沙箱运行镜像（docs/design/executor-v1.md 5.3）：Python 3.13 加预装的库，运行器作 1 号进程。
# 构建上下文是 executor/，要 BuildKit（RUN --mount，以及同目录的 Dockerfile.dockerignore）：
#   docker build -f executor/images/python313/Dockerfile -t agent-platform/sandbox-python313:dev executor
# - 基础镜像按多架构索引的摘要钉住（python:3.13-slim，Debian 13，Python 3.13.18）；
# - 预装的库按 requirements.lock 装，版本和哈希都钉死，只装 wheel；
# - 运行器装在 /opt/runner/runner，属主 root、只读；site-packages 里的 .pth 把 /opt/runner
#   加进 sys.path，所以 python -I 也能 -m runner.runner、-m runner.child；
# - /opt/agentplatform/runtime.json 是运行环境清单（docs/design/store-v1.md 8.3），按装好的库现生成；
# - /pkg 是解包用的 tmpfs 的挂载点（store-v1.md 8.2），镜像里是空目录，谁都不能写；
# - 卸掉 pip，不带编译器，删掉 shell，去掉所有 setuid、setgid 位；最后一步检查没有残留。

FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

# 连不上 PyPI 的开发机可以换成镜像站；装哪些文件由 requirements.lock 里的哈希决定
ARG PIP_INDEX_URL=https://pypi.org/simple

RUN --mount=type=bind,source=images/python313/requirements.lock,target=/tmp/requirements.lock \
    PIP_INDEX_URL="${PIP_INDEX_URL}" pip install --no-cache-dir --disable-pip-version-check \
      --no-deps --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
 && pip uninstall --yes --disable-pip-version-check pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip /root/.cache

COPY images/python313/agentplatform_runner.pth /usr/local/lib/python3.13/site-packages/
COPY runner /opt/runner/runner

# 字节码在镜像里现编（上下文里的本机缓存不要）；文件 0444、目录 0555。
# 删掉 shell 之后，后面的 RUN 只能用 exec 形式
RUN --mount=type=bind,source=images/python313/runtime_manifest.py,target=/tmp/runtime_manifest.py \
    find /opt/runner -name __pycache__ -prune -exec rm -rf {} + \
 && python3.13 -m compileall -q /opt/runner/runner \
 && mkdir /opt/agentplatform /pkg \
 && python3.13 -I -B /tmp/runtime_manifest.py /opt/agentplatform/runtime.json \
 && chown -R root:root /opt/runner /opt/agentplatform /pkg \
 && chmod -R a=r,a+X /opt/runner /opt/agentplatform /pkg \
 && find / -xdev -perm /6000 -exec chmod u-s,g-s {} + \
 && rm -f /usr/bin/sh /usr/bin/dash /usr/bin/bash /usr/bin/rbash

RUN --mount=type=bind,source=images/python313/check_image.py,target=/tmp/check_image.py \
    ["/usr/local/bin/python3.13", "-I", "-B", "/tmp/check_image.py"]

WORKDIR /workspace
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/python3.13", "-I", "-B", "-m", "runner.runner"]
