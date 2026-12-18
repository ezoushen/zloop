# Measuring test costs

Use the same Python environment and an absolute path to the benchmark in both clean
checkouts. Supply each checkout's expected full commit ID. For example, from each root run

```sh
ZLOOP_TEST_SLOTS=8 "$python" "$benchmark" "$sha" --group \
  tests/test_worker_reap.py tests/test_next_tickets.py tests/test_yield_gate_hook.py
```

Run A, B, B, A on an otherwise idle machine. Keep failures in the results.
Compare elapsed seconds and CPU seconds (user plus system) separately. For attribution,
replace `--group` with `--trace` to run each file alone. Tracing counts subprocess
requests from Python interpreters that inherited the audit hook. Shell-internal commands
and processes that reset the environment can be missed. No-op CPU probes estimate
startup cost only. Use the same Git on PATH for calibration as the units use.

## When to revisit fixture setup and sharding

Keep real repository setup unless isolation checks and timings on the target filesystem
show that copies save substantial CPU after each unit builds its own template. Compare
plain initialization and a seeded repository separately. Mutate a copy and check that
the original branch and working tree stay unchanged. Exclude linked worktrees and keep
temporary directories private to each unit.

Keep count-balanced shards until Linux test-step timings show a persistent imbalance.
Measure macOS queue delays separately. Any duration weights should ship with the tested
revision, use test counts for unknown units and preserve exact coverage across shards.
