FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest

RUN useradd -m -u 10001 -s /bin/bash sandbox
USER sandbox
WORKDIR /workspace
