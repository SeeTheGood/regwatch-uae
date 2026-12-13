.PHONY: install test lint demo ui ui-demo bench docker
install:   ; python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
test:      ; pytest -q
lint:      ; ruff check regwatch ui tests run_demo.py run_ui.py
demo:      ; python run_demo.py --dataset real
ui:        ; python run_ui.py
ui-demo:   ; python run_ui.py --reset
bench:     ; python benchmarks/benchmark.py
docker:    ; docker build -t regwatch-uae:latest . && docker run --rm -p 127.0.0.1:8765:8765 -v regwatch-uae-out:/data/out regwatch-uae:latest
