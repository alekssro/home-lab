FROM python:3.13-slim

ARG IMAGE_VERSION=v1.0.0

# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

LABEL org.opencontainers.image.version="${IMAGE_VERSION}"

WORKDIR /app

RUN pip install --no-cache-dir \
    fastapi==0.168.0 \
    uvicorn==0.57.0 \
    python-multipart==0.0.34 \
    wyoming==1.12.0

EXPOSE 8000

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
