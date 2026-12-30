# Python conversion reference

## How targets are built

- **One target per file.** Files in an import cycle share one `<dir>_cycleN` target in their nearest common directory. Imports inside functions and under `TYPE_CHECKING` count, because Gazelle turns them into deps.
- **Tests** use `pytest_test` from `tools/bazelify/pytest.bzl`. It runs from a real copy of the declared files, since Bazel's symlinks would let a test modify the real source tree.
- **Data:** every test gets `//tools/bazelify:data`, which holds non-Python files and test fixture directories. A fixture directory sits below the tests, contains no tests, and is not imported by name.
- **Installed-package lookups** such as `importlib.metadata.version("pkg")` work through `//tools/bazelify:dist_info`.
- **Pytest plugins** are listed in `tools/bazelify/plugins.bzl`, because no file imports them.
- **Relative imports** in a `src/` layout need the generated `gazelle:resolve` lines in the root `BUILD.bazel`, because Gazelle resolves them from the repo root.

## uv or pip

Both pin every package in `requirements_bazel.txt`, which is all Bazel reads.

- **uv** downloads the Python version it needs, exports `uv.lock` exactly, and pins for every platform.
- **pip** needs a matching `python3.X` on `PATH`, uses the versions in `uv.lock` as constraints, and pins for the current platform only. If CI runs on another platform, recommend uv.

## Stages and logs

`prepare`, `baseline`, `setup`, `generate`, `test`, `report`. Logs are in `WORK_DIR/logs/`, one per command.

## Errors

| Message or symptom | Cause | Fix |
|---|---|---|
| `pip needs a Python this project allows` | No suitable `python3.X` on `PATH` | Install one, or use uv |
| `lock` or `install` fails | A dependency can't be resolved or built | `--groups`, `--no-extras` or `--python` |
| `native tests: 0 cases` | pytest options need a plugin that isn't installed, or a build failed | Read `native_tests.log` and `install_project.log`; add the group that has the plugin |
| `manifest` fails | A wheel can't be built by Bazel | Look for the package in the log; it may have no wheel for this platform |
| `no such target '@@...pip//X'` | Wheel name and label differ, or the package is missing from the lock | Check the name in `requirements_bazel.txt` |
| `multiple targets ... may be imported with` | Two files have the same module name | Add `# gazelle:resolve py MODULE LABEL` to the root `BUILD.bazel` |
| `cycle in dependency graph` | A test helper or `conftest.py` is in a cycle; these are never merged | Report it with the path Bazel prints |
| `is not visible from` | A target was generated before the visibility setting | Rerun `--from generate` |
| `ModuleNotFoundError` only under Bazel | A dynamic import (`importlib`, plugin name in a string) | Add the dep with `# keep` |
| `FileNotFoundError` only under Bazel | The test reads a root-level or source file that isn't declared | Add it to `//tools/bazelify:data` |
| Tests skipped only under Bazel because a program is missing | Bazel gives tests a minimal `PATH` | Suggest `test --test_env=PATH` in `.bazelrc`; it makes results depend on the machine |
| `TIMEOUT`, or tests that pass one run and hang the next | Test files run at the same time and share a fixed port, file or database | Add `tags = ["exclusive"],  # keep` to **every** test target that uses the shared resource, including those that happened to pass |
| Test needs the network | Bazel's sandbox can block it on Linux | Add `tags = ["requires-network"],  # keep` |

## After applying

- New or changed imports: `bazel run //:gazelle`
- Changed dependencies: update `requirements_bazel.txt`, then `bazel run //:gazelle_python_manifest.update`. For a new pytest plugin, also edit `plugins.bzl`
- A new import cycle, or a new file under `src/`, needs a new `resolve` line or a merged target. There is no script for that yet; rerunning the dry run shows the lines to copy.
