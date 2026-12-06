ARG APP_BASE_IMAGE=quay.io/ascend/vllm-omni:v0.20.0
FROM ${APP_BASE_IMAGE}
ENV PYTHONUNBUFFERED=1 TORCH_DEVICE_BACKEND_AUTOLOAD=0 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY deploy/bin/ffmpeg /usr/local/bin/ffmpeg
RUN chmod +x /usr/local/bin/ffmpeg
COPY deploy/docker/app/wheels /wheels
COPY deploy/docker/app/requirements.app.lock /app/requirements.lock
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r /app/requirements.lock
COPY app.py config.py config.yaml .env.example llm.py registry.py requirements.txt /app/
COPY host /app/host
COPY server /app/server
COPY streamout /app/streamout
COPY tts /app/tts
COPY avatars /app/avatars
COPY utils /app/utils
COPY web /app/web
COPY assets /app/assets
COPY models /app/models
COPY deploy/cache /app/deploy/cache
EXPOSE 8010
CMD ["python", "app.py", "--transport", "webrtc", "--model", "remote_m150", \
     "--avatar_id", "wave_stage_man", "--listenport", "8010", "--config", "config.yaml"]
