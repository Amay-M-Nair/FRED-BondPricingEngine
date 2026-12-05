# Bond pricing engine: a reproducible container.
#
#   docker build -t yubi-bond-engine . && docker run --rm yubi-bond-engine
#
# runs the end-to-end demo on the sample data (about 15 s after the build). Other commands:
#
#   docker run --rm yubi-bond-engine python -m pytest            # the full test suite
#   docker run --rm yubi-bond-engine python -m bondengine --help # the command line
#   docker run --rm -p 8501:8501 yubi-bond-engine python -m streamlit run src/app/Home.py \
#       --server.address 0.0.0.0                                 # the app, on localhost:8501

# Python 3.11.9 (Debian slim), pinned by digest so every build starts from the same image.
FROM python:3.11.9-slim@sha256:8fb099199b9f2d70342674bd9dbccd3ed03a258f26bbd1d556822c6dfc60c317

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    MPLCONFIGDIR=/tmp

WORKDIR /app

# Exact versions of every package; --no-deps installs nothing that is not in the lock file.
COPY requirements.lock .
RUN pip install --no-deps -r requirements.lock

# The code (src/), the hash-checked data snapshots, the examples and the tests (see .dockerignore).
COPY . .

# Run as an unprivileged user.
RUN useradd --create-home engine && chown -R engine /app
USER engine

EXPOSE 8501
CMD ["python", "-m", "bondengine", "demo"]
