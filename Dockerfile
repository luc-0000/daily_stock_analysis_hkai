# HK.AI throwaway — remove after 2026-08-01
# Minimal Job-mode image. Pod runs `python main.py`, prints to stdout,
# exits. No HTTP server, no EXPOSE.
# Pod-exit dance (log + status.json upload) is layered by templates/deploy/Dockerfile.layer
# at the deploy repo, NOT here.
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai

COPY requirements.txt ./
RUN pip install --no-cache-dir --default-timeout=1000 \
    -i https://mirrors.aliyun.com/pypi/simple/ \
    -r requirements.txt

COPY . .

CMD ["python", "main.py"]
