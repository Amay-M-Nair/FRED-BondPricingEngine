# One-command routines. `make run` builds the container and runs the end-to-end demo.

IMAGE := yubi-bond-engine

.PHONY: run build test lint app local

run: build
	docker run --rm $(IMAGE)

build:
	docker build -t $(IMAGE) .

test: build
	docker run --rm $(IMAGE) python -m pytest

lint: build
	docker run --rm $(IMAGE) ruff check .

app: build
	docker run --rm -p 8501:8501 $(IMAGE) python -m streamlit run src/app/Home.py --server.address 0.0.0.0

# Without Docker: install the pinned packages into the current Python 3.11 and run the demo.
local:
	python -m pip install --no-deps -r requirements.lock
	python -m pip install --no-deps -e .
	python -m bondengine demo
