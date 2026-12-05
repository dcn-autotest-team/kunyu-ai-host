ARG ASR_BASE_IMAGE=quay.io/ascend/vllm-omni:v0.20.0
FROM ${ASR_BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /opt/kunyu-asr
COPY wheels /wheels
COPY requirements.txt /opt/kunyu-asr/requirements.txt
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r /opt/kunyu-asr/requirements.txt
COPY server.py /opt/kunyu-asr/server.py

EXPOSE 18800
HEALTHCHECK --interval=10s --timeout=6s --start-period=20s --retries=12 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18800/healthz', timeout=5).read(1)"

CMD ["python", "server.py"]
