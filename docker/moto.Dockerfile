# Emulator image for V2 runs. See docs/SAFETY.md.
#
# One Moto server on an internal Docker network; run containers reach it and nothing else.
# docproof/sandbox/moto.py starts and removes it:
#   docker build -f docker/moto.Dockerfile -t docproof-moto .
#
# Moto keeps all state in memory. It is given no credentials and never calls AWS.
FROM python:3.12-slim

ARG MOTO_VERSION=5.2.6
RUN pip install --no-cache-dir "moto[server]==${MOTO_VERSION}"

RUN useradd --create-home moto
USER moto
WORKDIR /tmp

# The root filesystem is read-only at run time, so Python must not try to write bytecode.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 5000
# One stream, so that `docker logs` keeps what Moto prints and what it logs in order.
CMD ["sh", "-c", "exec moto_server -H 0.0.0.0 -p 5000 2>&1"]
