ARG ASCEND_IMAGE=quay.io/ascend/vllm-omni:v0.20.0
FROM ${ASCEND_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/kunyu-render \
    MUSETALK_HOST=0.0.0.0 \
    MUSETALK_PORT=18830 \
    MUSETALK_BATCH=32


COPY requirements.txt /opt/kunyu-render/requirements.txt
COPY wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r /opt/kunyu-render/requirements.txt

COPY bin/ffmpeg /usr/local/bin/ffmpeg
RUN chmod +x /usr/local/bin/ffmpeg
COPY musetalk_server.py musetalk_api.py /opt/kunyu-render/
WORKDIR /root/musetalk-poc

EXPOSE 18830
HEALTHCHECK --interval=15s --timeout=10s --start-period=90s --retries=20 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18830/health', timeout=8).read(1)"

CMD ["bash", "-lc", "source /usr/local/Ascend/ascend-toolkit/set_env.sh && exec python /opt/kunyu-render/musetalk_server.py"]
