---
name: bazelify
description: Use when a repo that has no Bazel files should be moved, migrated or converted to Bazel, when someone asks to add Bazel, Bzlmod or Gazelle to an existing project, or asks whether a repo could build and test under Bazel.
compatibility: Needs git, Bazel or Bazelisk, Python 3.11+, network access, and uv or pip (Python repos) or Go (Go repos). Tested on macOS only.
---

# Bazelify

Convert as much of a repo to Bazel as possible, and prove it by comparing each test case with the native run. The first pass is always a dry run in a copy: the user sees the findings before anything touches their repo.

**Supported now:** Python and Go modules. Java and JS/TS are planned.

| Repo has | Script | Reference |
|---|---|---|
| Python | `bazelify_py.py` | `references/python.md` |
| `go.mod` | `bazelify_go.py` | `references/go.md` |

If it has neither, say it isn't supported yet and stop. If it has both, ask which to convert: the scripts can't yet combine them in one repo. The report lists files in other languages.

## 1. Dry run

```bash
python3 SKILL_DIR/scripts/SCRIPT dryrun REPO --work WORK_DIR
```

`SKILL_DIR` is the folder holding this file; use its absolute path. `WORK_DIR` is a new directory outside the repo. Needs `git`, `bazel` (or bazelisk) and Python 3.11+, plus `uv` or `pip` for Python repos, or `go` for Go repos. Python repos use `uv` if it's installed and `pip` otherwise. A first run downloads toolchains and can take several minutes, so run it in the background, or with the longest command timeout your tool allows. If a sandbox blocks the network or `WORK_DIR`, ask the user to allow the command.

Both the native and Bazel runs execute the repo's own build and test code. If the user didn't write or choose the repo, check with them first.

If it prints `STOPPED`, read the log it names, look up the error in the language's reference, fix the cause, and resume with `--from STAGE`. After three failed attempts at the same error, stop and report it.

## 2. Investigate

Read `WORK_DIR/REPORT.md`. Replace every `FILL IN` with a cause you confirmed in the logs or code, or "Not confirmed:" and your best guess.

Start with **Build errors**: one often explains most of the failures. If a BUILD-file change in `WORK_DIR/repo` fixes something, make it, then rerun with `--from test`, which keeps your edits. `--from generate` overwrites them. Fill in the causes after your last rerun, since each one rewrites the report (the old one becomes `REPORT.previous.md`).

A test that still fails goes in the report. Tests and application source stay as they are; source fixes are suggestions for the user.

## 3. Share the findings, then stop

Reply with these parts, in this order:

1. **Result:** tests passing under Bazel out of the native count, and files converted.
2. **Failing tests:** every test that failed or didn't run, with its cause and suggested fix. Group tests that share a cause, and link `FAILED_TESTS.txt` if there are more than about 20.
3. **Not converted:** what and why.
4. **Cycles:** share of files merged into one target, and what that costs.
5. **Decisions made for them:** ignored imports, hand edits, newly resolved dependency versions.
6. **What applying would do:** create a branch and add N files. End by asking whether to apply it.

Then end your turn. A request like "convert this repo" or "get it done quickly" asks for the dry run; applying needs a yes given after the findings.

## 4. Apply, after that yes

```bash
python3 SKILL_DIR/scripts/SCRIPT apply REPO --work WORK_DIR
```

This creates a `bazelify` branch, adds the files, reruns the tests and lists any difference from the dry run. Report the differences. Leave committing to the user.

## Quick reference

| Need | Do |
|---|---|
| Python: tests need another dependency group | `--groups test,dev --from baseline` |
| Python: choose the installer | `--installer pip` or `--installer uv`, in a new work directory |
| Python: optional dependencies won't install | `--no-extras --from baseline` |
| Wrong language version | `--python 3.11` or `--go 1.26.0`, in a new work directory |
| Native tests need more than 30 minutes | `--test-timeout MINUTES --from baseline` |
| Rerun after editing BUILD files | `--from test` |
| Error messages and how targets are built | The language's reference |

## Common mistakes

- **Trusting green targets.** A plain `py_test` on a pytest file passes without running a test, and Go tests can skip themselves when a file is missing. Compare test case counts, which the report does.
- **Calling Gazelle by hand first.** In Python, with a `src/` layout or an unresolved import it writes nothing.
- **Python: dropping lazy or `TYPE_CHECKING` imports to split a cycle.** Targets then lack files they need at run time. Keep the merged target and report its size.
