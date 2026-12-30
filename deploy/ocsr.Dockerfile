# DECIMER (OCSR) model service. Python 3.11, decimer 3.0.0 on ONNX Runtime, CPU only: DECIMER 3 (the
# default) and DECIMER 2 (the per-upload choice, `model=v2`). No TensorFlow, Keras or OpenCV.
#
# The build context is the REPOSITORY ROOT (path dependency on services/common). Fetch the weights
# first (deploy/weights/fetch.sh ocsr), then:
#   docker build -f deploy/ocsr.Dockerfile -t localhost/decimer-next/ocsr:local .
#
# Weights: the two model folders of decimer 3.0.0 (decimer_v3_onnx, decimer_v2_printed_onnx; 1.1 GB on disk,
# shared by all replicas), checked against the ocsr/ lines of deploy/weights/SHA256SUMS with
# `verify.sh --strict` (exactly those files, nothing else). DECIMER_MODEL_DIR points the library at them:
# it then uses them as they are and never downloads (a missing file is an error at start-up).
#
# Base image: see seg.Dockerfile (python 3.11 on Debian 13 trixie, tag and digest pinned).

ARG PYTHON_IMAGE=python:3.11.17-slim-trixie@sha256:cce12316475d7d56d605f76e1d811d0dc4e7227f2d4afd29951521264f504ff8
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff

FROM ${UV_IMAGE} AS uv

# ---- weights: the build context's copy, verified ---------------------------------------------
FROM ${PYTHON_IMAGE} AS weights
WORKDIR /w
COPY deploy/weights/verify.sh deploy/weights/SHA256SUMS ./
COPY deploy/weights/ocsr/ ./ocsr/
RUN sh verify.sh --strict ocsr /w/ocsr /w/SHA256SUMS
# Made ready for the runtime stage only AFTER the check (so the check sees exactly the listed files), as in
# seg.Dockerfile. pystow writes README.md into its home directory at import when the file is missing (a
# PermissionError on a read-only /models), so the file is there already. Modes are set outright (the build
# context's permissions are whatever the host's umask gave, and 002 would leave group-writable files): owner rw,
# everyone else read-only. Done here and not after the COPY into the runtime stage, where a chmod -R would store
# the 650 MB of weights a second time in a new layer.
RUN printf '%s\n' 'Model weights baked into the image at build time (deploy/weights/SHA256SUMS).' > /w/ocsr/README.md \
    && chmod -R u=rwX,go=rX /w/ocsr

# ---- builder ----------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /uvx /bin/
# git: not needed for decimer (a PyPI package), but harmless and keeps the three model builders alike.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src/services/ocsr
COPY services/common /src/services/common
COPY services/ocsr/pyproject.toml services/ocsr/uv.lock services/ocsr/README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --no-install-project
COPY services/ocsr/src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ---- runtime ----------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="decimer-ocsr" \
      org.opencontainers.image.description="DECIMER Image Transformer (OCSR) model service (decimer.ai)"

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent \
               --shell /usr/sbin/nologin app

# The weights (and pystow's README.md), checked in the weights stage: root-owned and read-only for the
# service. A check as the service user below proves that everything is readable and that nothing under
# /models is writable.
COPY --from=weights /w/ocsr/ /models/

COPY --from=builder /opt/venv /opt/venv
COPY deploy/healthcheck.py /usr/local/bin/healthcheck.py

# DECIMER_MODEL_DIR: decimer reads /models/decimer_v3_onnx and /models/decimer_v2_printed_onnx and never
# downloads. PYSTOW_HOME: pystow (a dependency of decimer) is pointed at the same read-only folder, which has
# its README.md already.
# DECIMER_NUM_THREADS: ONNX Runtime threads per model, 4 for a standalone run; compose sets it per replica
# (OCSR_THREADS).
# OCSR_ALLOW_WEIGHT_DOWNLOAD must stay unset: the service has no network and must fail loudly.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DECIMER_MODEL_DIR=/models \
    PYSTOW_HOME=/models \
    DECIMER_NUM_THREADS=4 \
    HOME=/tmp \
    PORT=8002

USER 10001:10001
# Smoke test at build time: imports only, no network. `import DECIMER` loads no model and creates nothing
# (the models are loaded when the service starts). No TensorFlow may be in the image.
RUN python -c "import decimer_ocsr, decimer_service, DECIMER, onnxruntime, rdkit, importlib.util as u; assert u.find_spec('tensorflow') is None; print('decimer', DECIMER.__version__, 'onnxruntime', onnxruntime.__version__, 'rdkit', rdkit.__version__)" \
    && test -r /models/README.md \
    && find /models -type f -exec head -c 1 {} + > /dev/null \
    && test -r /models/decimer_v3_onnx/encoder.onnx.data \
    && test -r /models/decimer_v2_printed_onnx/decoder_step.onnx \
    && [ -z "$(find /models -writable)" ] \
    && find /tmp -mindepth 1 -delete

EXPOSE 8002
# /readyz reads a real structure with both models (the selftest compares the SMILES; about 6 s with 2
# threads). Start-up is a few seconds (both models load in about 4 s; services/ocsr/README.md), and longer
# when the box is busy: 180 s of start period, left as it was. Once running, a check every 120 s (an idle service pays the selftest on
# each one); during start-up one every 5 s, so depends_on service_healthy does not wait a whole interval.
# --start-interval needs Docker 25 or newer.
HEALTHCHECK --interval=120s --timeout=40s --start-period=180s --start-interval=5s --retries=3 \
    CMD ["python", "/usr/local/bin/healthcheck.py", "8002", "/readyz", "35"]
CMD ["python", "-m", "decimer_ocsr"]
