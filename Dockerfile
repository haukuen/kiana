FROM --platform=$BUILDPLATFORM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

RUN apt-get update && \
    apt-get install -y ffmpeg && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

RUN pip3 --no-cache-dir install nb-cli

ENV TZ=Asia/Shanghai
ENV HOST=0.0.0.0

WORKDIR /app

COPY . /app/

RUN uv sync --locked

VOLUME ["/app/log"]

CMD ["nb", "run"]
