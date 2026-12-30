# Goals

What zloop is trying to improve or hold. Each baseline was measured at commit `eb3e7237`. Run each command from a
checkout of this repository; it prints `<metric> <number>`.

## Fewer runs stop for the owner

Of the last 10 confirmed autopilot runs, how many have a recorded stop to wait for the owner. Baseline 9; lower is
better. A stop counts when the run card's `terminal:` or `history:` line, or an event in its control record, says
`waiting-on-user`. A run without a control record can lose a stop: when its card goes straight from waiting to another
end, nothing keeps it, and the number reads too low. The same can happen when a fresh card is written over the waiting
one.

It reads the main checkout's `.scratch/`, which Git ignores, so it fails where fewer than 10 confirmed cards exist.

```sh
(cd "$(git rev-parse --path-format=absolute --git-common-dir)/.." && for f in .scratch/*/autopilot.md; do
  d=$(sed -nE 's/^confirmed: ([0-9-]{10}).*/\1/p' "$f" | head -1); [ -n "$d" ] || continue; n=0
  grep -qE '^(terminal|history):.*waiting-on-user' "$f" && n=1
  grep -qsE '"terminal": *"waiting-on-user"' "${f%.md}-control.json" && n=1
  echo "$d $n"
done | sort -s -k1,1 | tail -10 | awk '{n += $2} END {if (NR < 10) exit 1; print "runs_stopped_for_owner", n}')
```

## Script and hook code does not grow

Lines of script and hook code. Baseline 22345; no higher.

```sh
cat scripts/*.py hooks/*.py hooks/*.mjs hosts/pi/bootstrap.ts hosts/opencode/plugin.js | wc -l | awk '{print "code_lines", $1}'
```

## The documents agents read do not grow

Words in zloop's skills, agents, jobs, standards, host and runtime documents. Baseline 97262; no higher. `docs/` is not
counted, so neither are this page and the principles.

```sh
find skills runtime standards hosts agents bootstrap.md -name '*.md' -exec cat {} + | wc -w | awk '{print "agent_doc_words", $1}'
```

## The cross-host test keeps passing

It checks what every host shares, not the hosts installed on this machine. Baseline 1, a pass.

```sh
"$(git rev-parse --path-format=absolute --git-common-dir)/../.venv/bin/python" -B tests/test_cross_host.py && echo cross_host_passes 1
```
