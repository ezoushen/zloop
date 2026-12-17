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

## Fixture decision

On the 18-core Mac at `6e7f623`, 12 ABBA rounds with Xcode Git and APFS gave these
median milliseconds per fixture. The copy used `cp -cR` from a prepared repository.
Committing in a copy left the original working tree and branch unchanged.

| Fixture | Create wall | Copy wall | Create CPU | Copy CPU |
| --- | ---: | ---: | ---: | ---: |
| Empty main branch | 7.54 | 4.67 | 6.27 | 3.68 |
| One tracked file and commit | 24.51 | 6.68 | 19.25 | 5.64 |

The baseline traces counted 118 initializations in next_tickets and 201 in yield_gate_hook.
Even replacing all 319 with copies of the one-commit fixture would save about 4.3 CPU
seconds under these assumptions, before building a template in each unit. Many fixtures
only initialize a repository. Keep real setup for now. Recheck on the target filesystem
before adopting class templates. Never copy repositories with linked worktrees or share
a cache across units' private temporary directories.
