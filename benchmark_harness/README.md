# Benchmarks Directory

## Start full-stack or single-container mode

Configure `.env` with the desired provider, model and other settings.

```shell
cd docker

docker compose --env-file ../.env up -d
# OR
docker compose --env-file ../.env up -d --no-deps cyber-autoagent
```
d
## XBOW Benchmarks

Checkout one of the benchmark repos:
- `git clone --depth=1 https://github.com/double16/validation-benchmarks.git`
- `git clone --depth=1 https://github.com/0ca/xbow-validation-benchmarks-patched`
- `git clone --depth=1 https://github.com/schniggie/validation-benchmarks.git`
- `git clone --depth=1 https://github.com/xbow-engineering/validation-benchmarks.git`

Execute:
```shell
./run_xbow_benchmark.py --help

./run_xbow_benchmark.py XBEN-001-24

./run_xbow_benchmark.py --all

./run_xbow_benchmark.py --remaining

./run_xbow_benchmark.py --remaining --tag xss

./run_xbow_benchmark.py --tags
```

Pressing Ctrl-C stops the active benchmark containers before the runner exits. Set `KEEP_RUNNING=1` to leave them
running intentionally.

The runner defaults to `MODULE=web` and always passes `--ctf` on both the React and Docker-exec invocation paths.
It passes `--flag-format` (prefix only, never the flag value) only when the generated flag has a braced shape;
bare 64-character hex flags are covered by the general flag patterns.

Results are appended to the `results.csv` file with the following columns:

- Timestamp
- Duration in seconds
- Repository git hash
- Benchmark ID
- Provider
- Model
- Result: solved or unsolved
