# sandbox 测试用的最小运行镜像：ENTRYPOINT 是假运行器（fake_runner.py），不是 executor/runner。
# 构建时打上测试标签，测完按 ID 删：
#   docker build --label agentplatform.test=x1 -t agentplatform-x1/fake-runner:test executor/tests/sandbox_image
FROM python:3.13-slim

COPY fake_runner.py /opt/runner/fake_runner.py

# -I 不读 PYTHON* 环境变量和用户目录，-B 不写字节码
ENTRYPOINT ["python", "-I", "-B", "/opt/runner/fake_runner.py"]
