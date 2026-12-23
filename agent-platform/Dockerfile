FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends util-linux && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY agentplatform ./agentplatform
RUN pip install --no-cache-dir . && useradd -m ap && mkdir -p /data && chown ap /data
USER ap
ENV AP_DATA_DIR=/data
EXPOSE 8000
CMD ["agentplatform", "serve", "--host", "0.0.0.0", "--port", "8000"]
