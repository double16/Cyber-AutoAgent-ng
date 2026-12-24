#!/usr/bin/env bash

# pytest-cov combines per-worker .coverage.* files in the controller process
# under pytest-xdist, so coverage.json reflects the whole run. Remove stale
# per-worker files first so an aborted earlier run cannot pollute the combine.
rm -f .coverage .coverage.*

KMP_DUPLICATE_LIB_OK=TRUE UV_CACHE_DIR="$PWD/.uv-cache" \
  uv run pytest tests/ -q --tb=short --full-trace \
    -n auto --dist loadfile -p no:cacheprovider \
    --cov=src \
    --cov-branch \
    --cov-report=term-missing \
    --cov-report=xml \
    --cov-report=html \
    --cov-report=json:coverage.json
