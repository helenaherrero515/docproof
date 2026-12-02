# Sandbox image for V0 and V1 runs. See docs/SAFETY.md.
#
# One container per run, started with networking off:
#   docker build -f docker/sandbox.Dockerfile -t docproof-sandbox .
#   docker run --rm --network none docproof-sandbox aws --version
#
# The credentials below are dummies. Real credentials never enter this image.
FROM python:3.12-slim

ARG AWSCLI_VERSION=1.46.3
RUN pip install --no-cache-dir "awscli==${AWSCLI_VERSION}"

RUN useradd --create-home runner
USER runner
WORKDIR /work

ENV AWS_ACCESS_KEY_ID=AKIAEXAMPLE \
    AWS_SECRET_ACCESS_KEY=example \
    AWS_DEFAULT_REGION=us-east-1 \
    AWS_MAX_ATTEMPTS=1 \
    AWS_PAGER= \
    AWS_EC2_METADATA_DISABLED=true

CMD ["aws", "--version"]
