"""Render the dry-run findings. Slots marked FILL IN are for the agent."""
from collections import Counter, defaultdict

import results

FILL = "**FILL IN**"
LIMIT = 40  # list tests by name up to this many per error


def _counts(cases):
    n = Counter(v[0] for v in cases.values())
    return f"{n['passed']} passed, {n['failed']} failed, {n['skipped']} skipped or expected to fail"


def _error(detail):
    lines = [l.strip() for l in detail.splitlines() if l.strip()]
    marked = [l[1:].strip() for l in lines if l.startswith("E ")]
    return ((lines or ["no message"])[0] if not marked else marked[-1] if len(marked[0]) < 4 else marked[0])[:240]


def _failures(title, items, totals, causes=True):
    if not items:
        return [f"### {title}: none", ""]
    out = [f"### {title}: {len(items)}", ""]
    by_error = defaultdict(list)
    for test, detail in items:
        by_error[_error(detail)].append(test)
    for error, tests in sorted(by_error.items(), key=lambda x: -len(x[1])):
        out += [f"- **Error:** {error}" if "`" in error else f"- **Error:** `{error}`"]
        if "TIMEOUT" in error:
            out += ["  - **Hint:** tests that share a fixed port or file often hang when Bazel runs them at the same time"]
        if causes:
            out += [f"  - **Likely cause:** {FILL}", f"  - **Suggested fix:** {FILL}"]
        if len(tests) <= LIMIT:
            out += [f"  - `{t}`" for t in tests]
            continue
        files = Counter(t.split("::")[0] for t in tests)
        for f, n in sorted(files.items()):
            whole = "all " if n == totals[f] else ""
            out += [f"  - {whole}{n} tests in `{f}`"]
        out += ["  - Every test by name: `FAILED_TESTS.txt`"]
    return out + [""]


def _compare(s):
    """Compare runs, blaming tests with no result on the target that died."""
    c = results.compare(s["native"], s["bazel"])
    died = {s["bad_modules"][t]: t for t in s["bazel_bad_targets"]}
    blamed, rows = set(), []
    for test, detail in c["did_not_run"]:
        module = test.split("::")[0]
        while module and module not in died:
            module = module.rpartition(".")[0]
        if module and detail == "no result from Bazel":
            target = died[module]
            blamed.add(target)
            detail = f"`{target}` ended with {s['bazel_bad_targets'][target]}"
        parent = test.rpartition("/")[0]
        while parent and detail == "no result from Bazel":
            if s["bazel"].get(parent, ("",))[0] == "skipped":
                detail = f"skipped: {s['bazel'][parent][1]}"
            parent = parent.rpartition("/")[0]
        rows.append((test, detail))
    c["did_not_run"] = rows
    return c, blamed


def failed_tests(s):
    c, _ = _compare(s)
    return "".join(f"{group}\t{t}\t{_error(d)}\n" for group in ("bazel_only_failures", "did_not_run", "already_failing")
                   for t, d in c[group])


def render(s, repo, copy, logs):
    c, blamed = _compare(s)
    broken_files, skipped = set(s["broken_files"]), s.get("skipped_files", {})
    covered = [f for f in s["files"] if f in set(s["covered"]) and f not in broken_files and f not in s["unparsable"]]
    empty = [f for f in s["files"] if f not in s["covered"] and (copy / f).stat().st_size == 0]
    lost = [f for f in s["files"] if f not in covered and f not in empty and f not in skipped]
    elsewhere = s["files_total"] - len(s["files"])
    out = [f"# Bazel dry run: {repo.name}", "", "Nothing in the repo has been changed.", "",
           "## Summary", "",
           f"- **Tests natively:** {_counts(s['native'])}",
           f"- **Tests under Bazel:** {_counts(s['bazel'])}",
           f"- **{s['lang']} files converted:** {len(covered)} of {s['files_total']}" + "".join(
               f"; {n} {why}" for n, why in ((elsewhere, "test data, in separate projects or not buildable natively"), (len(empty), "empty"), (len(skipped), "left out by build tags"),
                                             (len(lost), "could not be converted")) if n),
           f"- **A deliberately failing test is reported as failing:** {'yes' if s['canary'] else 'NO: Bazel passes cannot be trusted'}",
           f"- **Rerunning Gazelle changes nothing:** {'yes' if s['stable'] else 'NO'}",
           f"- **{s['runtime']}; dependencies:** {s['lock']}", ""]
    if not s["native"]:
        out += ["**No native test results, so there is nothing to compare against.** See `logs/native_tests.log`.", ""]
    if s["build_errors"]:
        out += ["## Build errors", "", "Each of these can stop many targets and tests, so look here first.", ""]
        for e in s["build_errors"]:
            out += [f"- `{e}`", f"  - **Likely cause:** {FILL}", f"  - **Suggested fix:** {FILL}"]
        out += [""]
    totals = Counter(t.split("::")[0] for t in s["native"].keys() | s["bazel"].keys())
    out += ["## Failing tests", ""]
    out += _failures("Fail only under Bazel", c["bazel_only_failures"], totals)
    out += _failures("Passed natively but did not run under Bazel", c["did_not_run"], totals)
    out += _failures("Already failing natively", c["already_failing"], totals, causes=False)
    explained = {t for g in ("bazel_only_failures", "already_failing") for t, _ in c[g]}
    crashed = {t: v for t, v in s["bazel_bad_targets"].items() if t not in blamed and (v != "FAILED" or not any(
        x.split("::")[0].startswith(s["bad_modules"][t]) for x in explained))}
    if crashed:
        out += ["### Test targets that failed without test results", ""]
        out += [f"- `{t}`: {v}. **Likely cause:** {FILL}" for t, v in sorted(crashed.items())] + [""]
    out += ["## Not converted", ""]
    rows = [f"- `{d}/`: a separate project with its own build file; convert it on its own" for d in s["nested"]]
    rows += [f"- `{f}`: not valid {s['runtime']} ({e})" for f, e in s["unparsable"].items()]
    lost = [f for f in lost if f not in s["unparsable"]]
    rows += [f"- `{f}`: {why}" for f, why in sorted(s.get("not_converted", {}).items())]
    if skipped:
        rows += [f"- {len(skipped)} files left out by their build tags, as in a normal build: " + ", ".join(f"`{f}`" for f in sorted(skipped))]
    if lost:
        rows += [f"- {len(lost)} files whose targets don't build. **Reason:** {FILL}"] + [f"  - `{f}`" for f in lost]
    rows += [f"- {n} {lang} files: this skill doesn't convert {lang} yet" for lang, n in sorted(s.get("other_languages", {}).items())]
    rows += ["- Shell scripts, docs, lint, type checks and packaging get no targets. Keep using the current commands for those."]
    out += rows + [""]
    out += ["## Import cycles", ""]
    if s["cycles"]:
        n = sum(map(len, s["cycles"]))
        out += [f"{n} of {len(s['files'])} {s['lang']} files are in {len(s['cycles'])} cycle(s). Each cycle is one target, "
                "so editing any file in it rebuilds and retests everything that uses it.", ""]
        out += [f"- {len(x)} files: " + ", ".join(f"`{f}`" for f in x) for x in sorted(s["cycles"], key=len, reverse=True)] + [""]
    else:
        out += [s.get("no_cycles", "None."), ""]
    out += ["## Decisions made for you", ""]
    out += [f"- **Kept as test data, not targets:** `{d}/`, because no test imports it directly" for d in s["fixtures"]]
    if empty:
        out += [f"- **Empty files with no target:** {len(empty)}"]
    if s["ignored"]:
        out += ["- **Imports ignored because no installed package provides them:** "
                + ", ".join(f"`{n}`" for n in sorted(s["ignored"]))]
    if s.get("hand_edited"):
        out += ["- **Edited by hand:** " + ", ".join(f"`{f}`" for f in s["hand_edited"]) + f". **What and why:** {FILL}"]
    out += [f"- {d}" for d in s.get("decisions", [])] + [""]
    out += [f"## Files that would be added: {len(s['generated'])}", "", "`.gitignore` would also gain `/bazel-*`.", ""]
    out += [f"- `{f}`" for f in s["generated"]]
    return "\n".join(out + ["", f"Converted copy: `{copy}`  ", f"Logs: `{logs}`", ""])
