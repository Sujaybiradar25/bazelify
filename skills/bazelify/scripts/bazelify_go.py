#!/usr/bin/env python3
"""Dry-run a Go module's conversion to Bazel in a copy, then apply it on request.

  bazelify_go.py dryrun REPO --work DIR [--from STAGE]
  bazelify_go.py apply  REPO --work DIR

`dryrun` never writes to REPO. Logs, state and the report go to DIR.
"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import driver
import pygraph
import results
from driver import VERSIONS, Stop, copy_without_bazel


def sdk_version(go_mod, oldest):
    """The version go.mod asks for, or the oldest one rules_go can build with."""
    found = re.findall(r"^(?:go |toolchain go)(\d+)\.(\d+)(?:\.(\d+))?", go_mod, re.M)
    versions = [tuple(int(x or 0) for x in v) for v in found] + [tuple(map(int, oldest.split(".")))]
    return ".".join(map(str, max(versions)))


def scan(path):
    """(files in ./..., {folder starting with _: its files}, nested modules, count of non-vendored Go files)."""
    files = pygraph.Repo.walk(path)
    nested = sorted(f.rpartition("/")[0] for f in files if f.endswith("/go.mod") and not f.startswith("vendor/"))
    go = [f for f in files if f.endswith(".go") and not re.search(r"(^|/)vendor/", f)]
    mine, extra = [], {}
    for f in go:
        if any(f.startswith(d + "/") for d in nested) or re.search(r"(^|/)testdata/", f):
            continue
        if re.search(r"(^|/)_[^/]*/", f):
            extra.setdefault(f.rpartition("/")[0], []).append(f)
        else:
            mine.append(f)
    return mine, extra, nested, len(go)


def data_paths(root, test_file):
    """Files and folders outside testdata/ that a test names, relative to the repo."""
    root, d = Path(root), os.path.dirname(test_file)
    text = (root / test_file).read_text(errors="replace")
    out = set()
    for token in set(re.findall(r"[\w./-]*\w", " ".join(re.findall(r'"[^"\n]*"|`[^`]*`', text)))):
        p = os.path.normpath(os.path.join(d, token)) if not token.startswith("/") else ".."
        full = root / p
        if p.startswith("..") or p == "." or (d + "/").startswith(p + "/") or p.startswith(os.path.join(d, "testdata")):
            continue
        if full.exists() and full.name not in os.listdir(full.parent):
            continue  # differs only in case, which matters on Linux
        if full.is_file() and p != test_file and not p.endswith("BUILD.bazel"):
            out.add(p)
        elif full.is_dir() and any(f.is_file() and f.suffix != ".go" for f in full.iterdir()) and (
                token.startswith(".") or not any(full.glob("*.go"))):
            out.add(p)
    return out


def declare_data(root, test_files):
    """Add those paths to each go_test. Gazelle only adds the package's own testdata/, and not if a Go package is inside it."""
    root, shared, declared = Path(root), {}, {}
    by_dir = {}
    for f in test_files:
        by_dir.setdefault(os.path.dirname(f), set()).update(data_paths(root, f))
    for d, named in sorted(by_dir.items()):
        build, testdata = root / d / "BUILD.bazel", os.path.join(d, "testdata")
        paths = named | ({testdata} if any(f.is_file() and f.name != "BUILD.bazel" for f in (root / testdata).rglob("*")) else set())
        if not paths or not build.exists():
            continue
        globs, labels = set(), set()
        for p in paths:
            pattern = p + "/**" if (root / p).is_dir() else p
            owner = p if (root / p).is_dir() else os.path.dirname(p)
            while owner and not (root / owner / "BUILD.bazel").exists():
                owner = os.path.dirname(owner)
            pattern = pattern[len(owner) + 1:] if owner else pattern
            if owner == d:
                globs.add(pattern)
            else:
                shared.setdefault(owner, set()).add(pattern)
                labels.add(f"//{owner}:bazelify_data")

        def edit(m):
            rule = m[0]
            if re.search(r"^    data = [^\n]*(\n(?!    \w+ = |\)).*)*# keep$", rule, re.M):
                return rule  # from an earlier run, or edited by hand
            old = re.search(r'^    data = glob\(\["testdata/\*\*"\]\),\n', rule, re.M)
            patterns = sorted(globs | ({"testdata/**"} if old else set()))
            parts = ([f"glob({json.dumps(patterns)}, allow_empty = True)"] if patterns else []) + ([json.dumps(sorted(labels))] if labels else [])
            line = f"    data = {' + '.join(parts)},  # keep\n"
            return rule.replace(old[0], line) if old else rule[:-1] + line + ")"

        build.write_text(re.sub(r"^go_test\(\n.*?^\)", edit, build.read_text(), flags=re.M | re.S))
        if named:
            declared[d] = sorted(named)
    for owner, patterns in shared.items():
        build = root / owner / "BUILD.bazel"
        go = sorted(p for p in patterns if p.endswith(".go"))
        rest = sorted(patterns - set(go))
        srcs = " + ".join(([json.dumps(go)] if go else []) + ([f"glob({json.dumps(rest)}, allow_empty = True, exclude = [\"**/*.go\", \"BUILD.bazel\"])"] if rest else []))
        old = re.sub(r"\n*# Files that tests in other packages read\.\n# keep\nfilegroup\(\n.*?^\)\n", "\n", build.read_text(), flags=re.M | re.S)
        build.write_text(old.rstrip() + "\n\n# Files that tests in other packages read.\n# keep\nfilegroup(\n    name = \"bazelify_data\",\n"
                         f"    srcs = {srcs},\n"
                         "    visibility = [\"//:__subpackages__\"],\n)\n")
    return declared


class Run(driver.Driver):
    LANG, SUFFIX = "Go", ".go"
    FIXED = ["go.sum"]

    def detect(self):
        mod = self.copy / "go.mod"
        if not mod.exists():
            raise Stop("No go.mod at the top of the repo. Point at the directory that has one.")
        text = mod.read_text()
        sdk = self.opts.go or sdk_version(text, VERSIONS["oldest_go_sdk"])
        self.save(lang="Go", runtime=f"Go {sdk}", sdk=sdk, had_sum=(self.copy / "go.sum").exists(),
                  module=re.search(r'^module\s+"?([^\s"]+)', text, re.M)[1])

    def go_env(self):
        return {"GOTOOLCHAIN": "go" + self.state["sdk"]}

    def baseline(self):
        native = self.work / "native"
        shutil.rmtree(native, ignore_errors=True)
        copy_without_bazel(self.copy, native)
        for f in native.rglob("BUILD.bazel"):
            f.unlink()
        self.sh("go_version", "go", "version", cwd=native, env=self.go_env())
        code, text = self.sh("native_tests", "go", "test", "-json", "-count=1", "./...", cwd=native, ok="any",
                             env=self.go_env(), timeout=self.opts.test_timeout * 60)
        cases = results.parse_go_json(text)
        _, listed = self.sh("go_list", "go", "list", "-e", "-json=Dir,IgnoredGoFiles", "./...", cwd=native, ok="any", env=self.go_env())
        ignored, decoder, rest = [], json.JSONDecoder(), listed[max(listed.find("{"), 0):]
        while rest.startswith("{"):
            item, end = decoder.raw_decode(rest)
            rest = rest[end:].lstrip()
            d = os.path.relpath(os.path.realpath(item["Dir"]), os.path.realpath(native))
            ignored += [f if d == "." else f"{d}/{f}" for f in item.get("IgnoredGoFiles", [])]
        # The go command skips folders that start with _, often examples. Convert those that build.
        broken = {}
        for d in scan(native)[1]:
            code_d, text = self.sh("build_" + re.sub(r"\W", "_", d), "go", "build", "-o", os.devnull, f"./{d}", cwd=native, ok="any", env=self.go_env())
            if code_d:
                broken[d] = next((l for l in text.splitlines() if l and not l.startswith(("#", "go: "))), "see logs")
        self.save(native=cases, native_exit=code, tagged_out=ignored, broken_extra=broken)
        print(f"  native tests: {len(cases)} cases, exit {code}")
        if not cases:
            print("  WARNING: no native results, so Bazel results can't be compared. See logs/native_tests.log")

    def setup(self):
        if "broken_extra" not in self.state:
            raise Stop("This work directory has no baseline from this version of the script. Rerun with --from baseline.")
        v, s = VERSIONS, self.state
        for p in self.copy.rglob("BUILD.bazel"):
            if not str(p.relative_to(self.copy)).startswith("bazel-"):
                p.unlink()
        files, extra, nested, total = scan(self.copy)
        files = sorted(files + [f for d, fs in extra.items() if d not in s["broken_extra"] for f in fs])
        name = re.sub(r"[^a-z0-9_]", "_", self.repo.name.lower()).strip("_") or "repo"
        name = name if name[0].isalpha() else "m_" + name
        self.write(".bazelversion", v["bazel"] + "\n")
        self.write(".bazelrc", "test --test_output=errors\n\n# Record every Go test case, not only the target.\n"
                               "test --test_env=GO_TEST_WRAP_TESTV=1\n")
        self.write("MODULE.bazel", f'''module(name = "{name}")

bazel_dep(name = "rules_go", version = "{v['rules_go']}")
bazel_dep(name = "gazelle", version = "{v['gazelle']}")

go_sdk = use_extension("@rules_go//go:extensions.bzl", "go_sdk")
go_sdk.download(version = "{s['sdk']}")

go_deps = use_extension("@gazelle//:extensions.bzl", "go_deps")
go_deps.from_file(go_mod = "//:go.mod")

# Build dependencies from their published Go source, as `go build` does, and not from
# their own BUILD or .proto files, whose target names and generated code can differ.
go_deps.gazelle_default_attributes(
    build_file_generation = "clean",
    directives = ["gazelle:proto disable"],
)
''')
        if not s["had_sum"]:
            self.write("go.sum", "")
        vendored = (self.copy / "vendor").is_dir()
        self.write("BUILD.bazel", "\n".join([
            'load("@gazelle//:def.bzl", "gazelle")', "",
            f"# gazelle:prefix {s['module']}",
            "# gazelle:build_file_name BUILD.bazel",
            "# gazelle:proto disable_global",
            *[f"# gazelle:exclude {d}" for d in nested + sorted(s["broken_extra"]) + (["vendor"] if vendored else [])],
            'gazelle(name = "gazelle")', ""]))
        # On a case-insensitive disk Bazel reads a script named "build" as a BUILD file, unless BUILD.bazel exists.
        everything = pygraph.Repo.walk(self.copy)
        for f in everything:
            d, _, base = f.rpartition("/")
            if d and base.lower() == "build":
                self.write(f"{d}/BUILD.bazel", "")
        self.write(".bazelignore", "".join(d + "\n" for d in nested + (["vendor"] if vendored else [])))
        decisions = [f"**Go {s['sdk']} for both runs.** `go.mod` asks for "
                     f"{re.search(r'^go (.+)$', (self.copy / 'go.mod').read_text(), re.M)[1] if re.search(r'^go ', (self.copy / 'go.mod').read_text(), re.M) else 'no version'}"
                     f"; `rules_go` {v['rules_go']} needs at least {v['oldest_go_sdk']}."]
        if vendored:
            decisions.append("**`vendor/` is not used.** Bazel downloads the versions in `go.sum` instead.")
        if any(f.endswith(".proto") for f in everything):
            decisions.append("**Protobuf is not generated by Bazel.** The checked-in `.pb.go` files are used.")
        self.save(not_converted={f"{d}/": f"doesn't build natively either ({why})" for d, why in s["broken_extra"].items()},
                  files=files, nested=nested, files_total=total, unparsable={}, cycles=[], fixtures=[], ignored={},
                  no_cycles="None. The Go compiler rejects import cycles between packages.", decisions=decisions,
                  lock="from go.mod and go.sum",
                  other_languages=self.other_languages([f for f in everything if not re.search(r"(^|/)(vendor|testdata)/", f)
                                                        and not any(f.startswith(d + "/") for d in nested)]))

    def generate(self):
        self.sh("gazelle", "bazel", "run", "//:gazelle")
        self.sh("mod_tidy", "bazel", "mod", "tidy")
        declared = declare_data(self.copy, [f for f in self.state["files"] if f.endswith("_test.go")])
        decisions = [d for d in self.state["decisions"] if not d.startswith("**Test data")]
        if declared:
            decisions.append("**Test data found by reading paths in the test code:** " + "; ".join(
                f"`{d or '.'}` reads " + ", ".join(f"`{p}`" for p in ps) for d, ps in sorted(declared.items())))
            if shutil.which("buildifier"):
                self.sh("buildifier", "buildifier", *[f for f in self.generated() if f.endswith("BUILD.bazel")])
        self.save(decisions=decisions)
        self.save(snapshot=self._contents())

    def test(self):
        super().test()
        covered = set(self.state["covered"])
        self.save(skipped_files={f: "left out by its build tags, as in a normal `go build`"
                                 for f in self.state["tagged_out"] if f in self.state["files"] and f not in covered})

    def generated(self):
        return [f for f in super().generated() if f != "go.sum" or not self.state["had_sum"]]

    def canary(self):
        return {"canary_test.go": 'package canary\n\nimport "testing"\n\nfunc TestCanary(t *testing.T) { t.Fatal("canary") }\n',
                "BUILD.bazel": 'load("@rules_go//go:def.bzl", "go_test")\n\ngo_test(\n    name = "canary_test",\n    srcs = ["canary_test.go"],\n)\n'}

    def module_of(self, label):
        d = label.lstrip("/").split(":")[0]
        return f"{self.state['module']}/{d}" if d else self.state["module"]

    def read_results(self, xml_files):
        out = {}
        for p in xml_files:
            d = str(Path(p).parent.parent).partition("/testlogs")[2].strip("/")
            for key, (status, detail) in results.parse_junit([p]).items():
                results.record(out, f"{self.module_of('//' + d)}::{results.go_name(key.partition('::')[2])}", status, results.go_detail(detail))
        return results.explain_parents(out)


def options(ap):
    ap.add_argument("--go", help="Go SDK version, such as 1.26.0")


if __name__ == "__main__":
    driver.main(Run, __doc__, options)
