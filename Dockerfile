FROM python:3.15-alpine AS compile-image

WORKDIR /app

# Build deps for pip packages that need compilation (PyTgCrypto etc.)
RUN apk add --no-cache --virtual .build-deps \
    gcc \
    musl-dev \
    git

# Install python deps (PIP_INDEX_URL can be overridden for mirrors)
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt /app/
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt

# Install rclone (runtime binary)
RUN apk add --no-cache rclone


FROM python:3.15-alpine AS runtime-image

WORKDIR /app

ENV PYTHONUNBUFFERED=1

# Runtime system deps
RUN apk add --no-cache ca-certificates tzdata

# Copy installed deps from build stage
COPY --from=compile-image /usr/local/lib/python3.15/site-packages /usr/local/lib/python3.15/site-packages

# Copy rclone to the path expected by the app (matches code default: ./rclone/rclone)
COPY --from=compile-image /usr/bin/rclone /app/rclone/rclone

# Copy app source code
COPY . /app

CMD ["python", "media_downloader.py"]
