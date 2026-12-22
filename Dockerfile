FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py /app/app.py
COPY fetal_api/ /app/fetal_api/
COPY templates /app/templates

EXPOSE 8899

# 系统 bindv6only=0，gunicorn 不强制 V6ONLY，绑定 [::] 即为双栈（IPv4 走 v4-mapped）
CMD ["gunicorn", \
     "--workers", "2", \
     "--threads", "4", \
     "--bind", "[::]:8899", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "--log-level", "info", \
     "app:app"]
