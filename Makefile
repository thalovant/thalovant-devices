PYTHON ?= python3

.PHONY: test deb clean

test:
	$(PYTHON) -m pytest tests -q

deb:
	dpkg-buildpackage -us -uc -b
	mkdir -p dist && mv ../thalovant-devices_*.deb dist/

clean:
	rm -rf build dist *.egg-info src/*.egg-info .pytest_cache
