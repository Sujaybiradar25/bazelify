# Go conversion reference

## How targets are built

- **One `go_library` and one `go_test` per package**, plus a `go_binary` for each `main`. Go compiles whole packages, so this is the smallest size. Cycles between packages can't exist.
- **Same Go version for both runs.** `rules_go` needs a minimum version, so an older `go.mod` is tested with that instead. The report says which.
- **Dependencies** come from `go.mod` and `go.sum`. Their own BUILD and `.proto` files are ignored, as `go build` does.
- **Generated code:** checked-in `.pb.go` files are used. Bazel doesn't regenerate them.
- **Test data:** `testdata/` and any other file or folder named in the test code, including `.go` files that a test opens, marked `# keep`.
- **Left out:** nested modules, `vendor/`, and folders starting with `_` that don't build natively.

## Errors

| Message or symptom | Cause | Fix |
|---|---|---|
| `no such file or directory` only under Bazel | The test builds a path the script couldn't see | Add the file to the test's `data`, marked `# keep` |
| Tests skip or fail only under Bazel, and the code uses `runtime.Caller` | Bazel shortens source paths, so paths built from them don't exist | Report it. Suggest a relative path or `//go:embed` in the source |
| `panic(nil)`, TLS, HTTP or other standard-library behaviour differs only under Bazel | `go build` keeps old behaviour for an older `go` line in `go.mod` (its default `GODEBUG`); `rules_go` doesn't | Report it, since built programs differ too. Compare `go list -f '{{.DefaultGODEBUG}}'`; suggest raising the `go` line, or `//go:debug` lines |
| A test expects `false` for a symlink, or a folder is missing | Bazel gives tests symlinks, and leaves out nested modules | Report it |
| `exec: "go": executable file not found` | The test runs the `go` command or `packages.Load`; Bazel tests get a minimal `PATH` | Report it, and suggest keeping it as a separate `go test` step |
| `no such target '@@gazelle++go_deps+X//...'` | A dependency's own BUILD files are in use | Check that `gazelle_default_attributes` is still in `MODULE.bazel` |
| `missing strict dependencies` | An import Gazelle couldn't resolve | Add `# gazelle:resolve go IMPORT LABEL` to the root `BUILD.bazel` |
| cgo: header or library not found | It uses a system library through `pkg-config` or a path outside the repo | Needs a `cc_library` for it; report it if there isn't a simple one |
| Compiles only with `-tags` | Bazel builds with no extra tags | Add `# gazelle:build_tags TAG` and `gotags = ["TAG"]`, if the user wants it |
| `TIMEOUT`, or a different result on each run | Tests share a fixed port. Some repos are also flaky natively | Rerun natively to compare. Add `tags = ["exclusive"],  # keep` to every test that uses the port |

## After applying

- New files or imports: `bazel run //:gazelle`
- Changed `go.mod`: `go mod tidy`, then `bazel mod tidy`
- New test data outside `testdata/`: add it to that test's `data` by hand
