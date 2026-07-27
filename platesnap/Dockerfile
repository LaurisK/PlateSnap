# Local Home Assistant add-on. Supervisor passes BUILD_FROM per arch; default lets
# `docker build` work standalone too.
ARG BUILD_FROM=python:3.12-slim
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1

# ffmpeg + libgl/glib for OpenCV RTSP decoding (opencv-python-headless).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg libgl1 libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install \
        "opencv-python-headless>=4.9" \
        "onnxruntime>=1.17" \
        "fast-alpr>=0.1" \
        "paho-mqtt>=2.0"

WORKDIR /app
COPY anpr_core.py run.py /app/

# Pre-cache the yolov9 plate detector + cct-xs OCR ONNX models into the image so the
# first car doesn't wait on (or require) a download.
RUN python -c "import anpr_core; anpr_core.get_alpr()"

CMD ["python", "/app/run.py"]
