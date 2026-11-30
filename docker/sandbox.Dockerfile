# Build-time base pinned to the Python 3.12 slim manifest observed for this environment.
# Runtime containers have --network=none and never install packages.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m pip install --no-cache-dir \
        pytest==8.3.5 PyYAML==6.0.2 pydantic==2.10.6 python-dotenv==1.0.1 \
    && git --version \
    && python3 -c "import dotenv, pydantic, pytest, yaml; print(pytest.__version__, yaml.__version__, pydantic.__version__)"

WORKDIR /workspace
USER 65534:65534
