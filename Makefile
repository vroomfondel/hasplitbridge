.PHONY: tests help install lint format isort tcheck commit-checks prepare gitleaks distcheck pypibuild pypipush container container-local build
SHELL := /usr/bin/bash
.ONESHELL:

venv_activated=if [ -z $${VIRTUAL_ENV+x} ]; then printf "activating venv...\n" ; source .venv/bin/activate ; else printf "venv already activated\n"; fi

help:
	@printf "\ninstall\n\tinstall requirements\n"
	@printf "\nformat\n\tauto-format + fix imports with ruff\n"
	@printf "\nisort\n\talias: only fix import order with ruff (ruff check --select I --fix)\n"
	@printf "\nlint\n\tcheck formatting + lint with ruff (non-mutating)\n"
	@printf "\ntcheck\n\tstatic type checks with mypy (strict)\n"
	@printf "\ntests\n\tLaunch tests\n"
	@printf "\nprepare\n\tLaunch tests and commit-checks\n"
	@printf "\ncommit-checks\n\trun pre-commit checks on all files\n"
	@printf "\ngitleaks\n\tscan repo for leaked secrets\n"
	@printf "\ndistcheck\n\tbuild the distribution and verify it carries no files that must not ship\n"
	@printf "\npypibuild\n\tbuild package for pypi (includes distcheck)\n"
	@printf "\npypipush\n\tpush package to pypi (only on explicit request)\n"
	@printf "\ncontainer\n\tbuild + push multi-arch image to ghcr.io (only on explicit request)\n"
	@printf "\ncontainer-local\n\tbuild image for the local arch only (no push)\n"
	@printf "\nbuild\n\talias of container\n"

install: .venv

.venv: .venv/touchfile

# All deps (runtime + dev) come from pyproject.toml, there are no requirements*.txt files to keep in sync.
.venv/touchfile: pyproject.toml
	test -d .venv || python3.14 -m venv .venv
	source .venv/bin/activate
	pip install -e ".[dev]"
	touch .venv/touchfile

tests: .venv
	@$(venv_activated)
	pytest

# ruff covers formatting + import sorting + linting (replaces black + isort).
format: .venv
	@$(venv_activated)
	ruff format .
	ruff check --fix .

# Kept for the old target name: only the import-order fix, nothing else.
isort: .venv
	@$(venv_activated)
	ruff check --select I --fix .

lint: .venv
	@$(venv_activated)
	ruff format --check .
	ruff check .

tcheck: .venv
	@$(venv_activated)
	mypy .

gitleaks: .venv .git/hooks/pre-commit
	@$(venv_activated)
	pre-commit run gitleaks --all-files

.git/hooks/pre-commit: .venv
	@$(venv_activated)
	pre-commit install

commit-checks: .git/hooks/pre-commit
	@$(venv_activated)
	pre-commit run --all-files

prepare: tests commit-checks

# --- PyPI packaging -----------------------------------------------------
# Project name is `hasplitbridge` (pyproject.toml), so hatch emits
# dist/hasplitbridge-<version>.* (PEP 625 normalized, no separators to fold).
# Version is dynamic, read from hasplitbridge/__init__.py.
PKG_SOURCES := $(shell find hasplitbridge -type f -name '*.py')
VERSION := $(shell $(venv_activated) > /dev/null 2>&1 && hatch version 2>/dev/null || echo HATCH_NOT_FOUND)

dist/hasplitbridge-$(VERSION).tar.gz dist/hasplitbridge-$(VERSION)-py3-none-any.whl dist/.touchfile: $(PKG_SOURCES) pyproject.toml
	@printf "VERSION: $(VERSION)\n"
	@$(venv_activated)
	hatch build --clean
	@touch dist/.touchfile

# Refuses to let a build artifact leave the machine if it carries a git-crypt
# protected path or any file outside the allowlist that pyproject.toml declares.
# Gates `pypibuild` and `pypipush`.
distcheck: .venv dist/hasplitbridge-$(VERSION).tar.gz dist/hasplitbridge-$(VERSION)-py3-none-any.whl
	@$(venv_activated)
	python repo_scripts/check_dist_secrets.py

pypibuild: distcheck

dist/.touchfile_push: dist/hasplitbridge-$(VERSION).tar.gz dist/hasplitbridge-$(VERSION)-py3-none-any.whl
	@$(venv_activated)
	$(MAKE) distcheck
	hatch publish -r main
	@touch dist/.touchfile_push

pypipush: .venv dist/.touchfile_push

# --- Container image (ghcr.io) ------------------------------------------
# The multi-arch build + push is driven by repo_scripts/build-container-multiarch.sh,
# which logs in to ghcr.io and pushes ghcr.io/<owner>/hasplitbridge (config in
# repo_scripts/include.sh / include.local.sh). See Dockerfile.
container:
	./repo_scripts/build-container-multiarch.sh

container-local:
	./repo_scripts/build-container-multiarch.sh onlylocal

build: container
