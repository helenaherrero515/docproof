# Sandbox image for V0 and V1 runs against AWS CLI v2. See docs/SAFETY.md.
#
# The second target next to docker/sandbox.Dockerfile (CLI v1). Same base image, user,
# workdir and dummy environment, so docproof.sandbox.runner treats both alike and the CLI
# is the only thing that differs between them:
#   docker build -f docker/sandbox-v2.Dockerfile -t docproof-sandbox-v2 .
#   docker run --rm --network none docproof-sandbox-v2 aws --version
#
# CLI v2 is not on PyPI. It comes from the official installer, pinned to one version and
# checked against the SHA-256 below before anything from it runs. The checksums were taken
# from archives whose PGP signatures (the .zip.sig next to each one) were good for the AWS
# CLI team key FB5D B77F D5C1 18B8 0511 ADA8 A631 0ACC 4672 475C. To move the pin, download
# the new archive and signature, run `gpg --verify <zip>.sig <zip>`, then replace the
# version and both checksums.
#
# 2.43.2 is the release tagged at commit 8bcc298 of the aws-cli v2 branch, the commit the
# branch-drift backtest reads its examples from (docproof/eval/manifests/aws-cli-v1.yaml).
#
# The credentials below are dummies. Real credentials never enter this image.
FROM python:3.12-slim AS installer

ARG AWSCLI_VERSION=2.43.2
ARG AWSCLI_SHA256_AMD64=2202f3325020120d15bb607616addab35844abc415ed948a325aa8d6b634b705
ARG AWSCLI_SHA256_ARM64=52e04e8ca1543c04096cbea59e5cad719b7f3fbefe78745ada59eab35cee1a04
ARG TARGETARCH

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "${TARGETARCH}" in \
        amd64) arch=x86_64; sha256="${AWSCLI_SHA256_AMD64}" ;; \
        arm64) arch=aarch64; sha256="${AWSCLI_SHA256_ARM64}" ;; \
        *) echo "no AWS CLI v2 installer is pinned for ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl --fail --silent --show-error --location --output /tmp/awscliv2.zip \
        "https://awscli.amazonaws.com/awscli-exe-linux-${arch}-${AWSCLI_VERSION}.zip"; \
    echo "${sha256}  /tmp/awscliv2.zip" | sha256sum --check --strict -; \
    unzip -q /tmp/awscliv2.zip -d /tmp; \
    /tmp/aws/install --install-dir /usr/local/aws-cli --bin-dir /usr/local/bin; \
    rm -rf /tmp/awscliv2.zip /tmp/aws


FROM python:3.12-slim

# The install is self-contained: its own Python and botocore, with the service models
# under /usr/local/aws-cli/v2/current/dist/awscli/botocore/data.
COPY --from=installer /usr/local/aws-cli /usr/local/aws-cli
RUN ln -s /usr/local/aws-cli/v2/current/bin/aws /usr/local/bin/aws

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
