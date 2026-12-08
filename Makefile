PYTHON ?= python3
.PHONY: test
test:
	node --test tests/*.test.mjs
	$(PYTHON) tools/test-python.py
