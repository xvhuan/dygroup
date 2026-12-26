FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY .vendor/dyonebot/ /srv/upstream/
ENV PYTHONPATH=/srv/upstream/dy-bot:/srv/upstream/dy-bot/proto:/srv/upstream/douyin-spider PYTHONUNBUFFERED=1 BIND_HOST=0.0.0.0
COPY app/ app/
CMD ["python", "-m", "app.main"]
