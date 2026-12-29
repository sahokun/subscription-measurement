FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git procps ripgrep \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /home/bench /work \
 && chmod 1777 /home/bench /work
ENV HOME=/home/bench PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
