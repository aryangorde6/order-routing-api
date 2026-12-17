# Uses the virtual environment's Python if there is one, else python3.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: install run test demo check reset

install:
	$(PYTHON) -m pip install -r requirements.txt

run:
	$(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port 8000

test:
	$(PYTHON) -m pytest -q

demo:
	$(PYTHON) scripts/demo_batch.py

check:
	$(PYTHON) scripts/check_data.py

reset:
	$(PYTHON) scripts/reset_db.py
