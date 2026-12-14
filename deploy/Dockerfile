FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir --upgrade pip "setuptools>=84.1.0" \
    && pip install --no-cache-dir -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps .

ENV AVC_DRY_RUN=true
ENV PYTHONUNBUFFERED=1

RUN useradd -m -u 10001 -s /bin/bash avc
USER avc

HEALTHCHECK --interval=60s --timeout=15s --start-period=10s --retries=3 CMD ["avc", "health"]

ENTRYPOINT ["avc"]
CMD ["sprint"]
