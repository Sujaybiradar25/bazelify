"""Read JUnit XML and compare native test cases with Bazel ones."""
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict


def parse_junit(paths):
    out = {}
    for p in paths:
        try:
            tree = ET.parse(p)
        except (ET.ParseError, OSError):
            continue
        for case in tree.iter("testcase"):
            errors = [e.get("message") or "" for e in case.iter("error")]
            if case.get("classname") is None or any(e.startswith("exited with error code") for e in errors):
                continue  # Bazel's placeholder for a target that crashed before reporting
            key = f"{case.get('classname')}::{case.get('name')}" if case.get("classname") else \
                f"{case.get('name')}::(could not be collected)"
            status, detail = "passed", ""
            for child in case:
                if child.tag in ("failure", "error"):
                    status, detail = "failed", f"{child.get('message') or ''}\n{child.text or ''}".strip()
                elif child.tag == "skipped":
                    status, detail = "skipped", child.get("message") or ""
                    if detail in ("", "Skipped"):
                        detail = child.text or detail
            if out.get(key, ("",))[0] != "failed":
                out[key] = (status, detail)
    return out


def compare(native, bazel):
    """Put every test that is not healthy in exactly one group."""
    r = {"matched": 0, "already_failing": [], "bazel_only_failures": [], "did_not_run": []}
    for t in sorted(native.keys() | bazel.keys()):
        n, b = native.get(t), bazel.get(t)
        if n and n[0] == "failed":
            r["already_failing"].append((t, n[1]))
        elif b and b[0] == "failed":
            r["bazel_only_failures"].append((t, b[1]))
        elif n and n[0] == "passed" and (not b or b[0] != "passed"):
            r["did_not_run"].append((t, f"skipped: {b[1]}" if b else "no result from Bazel"))
        elif n and b and n[0] == b[0]:
            r["matched"] += 1
    return r


def go_detail(text):
    """Drop the lines `go test` prints around a test's own output."""
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if l and not re.match(r"=== |--- |FAIL\b|PASS$|exit status|Failed$|ok\s", l)]
    # Put assertions first: tests often log a lot before them.
    return "\n".join(sorted(lines, key=lambda l: not re.match(r"\w+\.go:\d+: ", l)))


def go_name(name):
    """Subtests named after a temp directory or a pointer get a new name on every run."""
    return re.sub(r"0x[0-9a-f]{9,}", "<address>", re.sub(r"/[^\s]*/(?:T|tmp|_tmp)/\S*", "/<temp path>", name))


def record(cases, key, status, detail):
    """Tests can share a name once it is normalised. Then a failure must not be hidden."""
    if cases.get(key, ("",))[0] != "failed":
        cases[key] = (status, detail)


def explain_parents(cases):
    for key, (status, detail) in cases.items():
        if status == "failed" and not detail and any(k.startswith(key + "/") and v[0] == "failed" for k, v in cases.items()):
            cases[key] = (status, "a subtest failed")
    return cases


def parse_go_json(text):
    """Test cases from `go test -json`, named PACKAGE::TEST."""
    out, output, failed_packages = {}, defaultdict(list), {}
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        action, pkg, test = e.get("Action"), e.get("Package"), e.get("Test")
        if action in ("output", "build-output"):
            output[e.get("ImportPath") or (pkg, test)].append(e["Output"])
        elif test and action in ("pass", "fail", "skip"):
            detail = "" if action == "pass" else go_detail("".join(output[pkg, test]))
            record(out, f"{pkg}::{go_name(test)}", {"pass": "passed", "fail": "failed", "skip": "skipped"}[action], detail)
        elif action == "fail" and pkg:
            failed_packages[pkg] = e.get("FailedBuild")
    for pkg, build in failed_packages.items():
        if build:
            out[f"{pkg}::(did not build)"] = ("failed", go_detail("".join(output[build])))
        elif not any(k.startswith(pkg + "::") and v[0] == "failed" for k, v in out.items()):
            out[f"{pkg}::(package failed)"] = ("failed", go_detail("".join(output[pkg, None])))
    return explain_parents(out)
