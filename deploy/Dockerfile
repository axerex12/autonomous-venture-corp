FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir .

RUN useradd -m -u 10001 -s /bin/bash avc
USER avc

ENTRYPOINT ["avc"]
CMD ["sprint"]
