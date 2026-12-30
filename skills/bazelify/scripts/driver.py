"""Steps every language shares: copy the repo, run Bazel, compare, report and apply."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pygraph
import report

HERE = Path(__file__).resolve().parent
VERSIONS = json.loads((HERE / "versions.json").read_text())
STAGES = ["prepare", "baseline", "setup", "generate", "test", "report"]
COMMON = ["MODULE.bazel", "MODULE.bazel.lock", ".bazelversion", ".bazelrc", ".bazelignore"]
OTHER = {"go": "Go", "java": "Java", "kt": "Kotlin", "js": "JavaScript", "jsx": "JavaScript", "ts": "TypeScript", "tsx": "TypeScript",
         "rs": "Rust", "c": "C/C++", "cc": "C/C++", "cpp": "C/C++", "pyx": "Cython", "proto": "Protobuf"}
NETWORK = re.compile(r"Error accessing registry|Failed to fetch|Error downloading|error sending request")


class Stop(Exception):
    pass


def redact(text):
    """Remove credentials from URLs, such as a private package proxy's."""
    text = re.sub(r"(\w+://)[^\s/@:]*:(?!\d+(?:/|\s|$))\S*@", r"\1***@", text)  # a password can contain / or @
    text = re.sub(r"(\w+://)[^/\s@]+@", r"\1***@", text)
    return re.sub(r"(?i)([?&](?:access_|auth_)?(?:token|key|password|signature|sig)=)[^&\s]+", r"\1***", text)


def copy_without_bazel(src, dst):
    """Copy for the native run. Following bazel-bin would collect every dependency's tests."""
    def ignore(d, names):
        d = Path(d)
        return {n for n in names if (n.startswith("bazel-") and (d / n).is_symlink())
                or (d / n) == src / "tools/bazelify"}
    shutil.copytree(src, dst, symlinks=True, ignore=ignore)


class Driver:
    LANG = SUFFIX = RUNTIME = None
    FIXED = []

    def __init__(self, repo, work, opts):
        self.repo, self.work, self.opts = Path(repo).resolve(), Path(work).resolve(), opts
        if self.work == self.repo or self.repo in self.work.parents:
            raise Stop("--work must be outside the repo")
        self.copy = self.work / "repo"
        self.logs = self.work / "logs"
        self.state_file = self.work / "state.json"
        self.state = json.loads(self.state_file.read_text()) if self.state_file.exists() else {}

    # -- helpers ---------------------------------------------------------
    def sh(self, log, *cmd, cwd=None, ok=(0,), timeout=3600, env=None):
        self.logs.mkdir(parents=True, exist_ok=True)
        path = self.logs / f"{log}.log"
        for attempt in range(3):
            try:
                with open(path, "w") as f:
                    code = subprocess.run([str(c) for c in cmd], cwd=cwd or self.copy, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          timeout=timeout, env={**os.environ, **(env or {})}).returncode
            except subprocess.TimeoutExpired:
                raise Stop(f"{log} took longer than {timeout}s. Log: {path}")
            finally:
                text = redact(path.read_text(errors="replace"))
                path.write_text(text)
            if code == 0 or (ok != "any" and code in ok) or not NETWORK.search(text):
                break
            print(f"  network problem in {log}, retrying")
        if ok != "any" and code not in ok:
            raise Stop(f"{log} failed (exit {code}). Log: {path}\n" + "\n".join(text.splitlines()[-25:]))
        return code, text

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, check=True).stdout

    def write(self, rel, text):
        p = self.copy / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def save(self, **kw):
        self.state.update(kw)
        self.state_file.write_text(json.dumps(self.state, indent=1))

    def is_git(self):
        return (self.repo / ".git").exists()

    # -- stages ----------------------------------------------------------
    def prepare(self):
        if self.copy.exists():
            raise Stop(f"{self.copy} already exists. Use a new --work directory, or --from to resume.")
        for f in pygraph.Repo.walk(self.repo):
            if f.rpartition("/")[2] in ("BUILD", "BUILD.bazel", "WORKSPACE", "WORKSPACE.bazel", "MODULE.bazel"):
                raise Stop(f"This repo already has Bazel files ({f}). Converting it again could overwrite them.")
        self.work.mkdir(parents=True, exist_ok=True)
        dirty = False
        if self.is_git():
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", self.repo, self.copy], check=True)
            for f in self.git("ls-files", "-z", "-m", "-o", "--exclude-standard").split("\0"):
                src = self.repo / f
                if f and src.is_file():
                    dirty = True
                    (self.copy / f).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, self.copy / f)
            for f in self.git("ls-files", "-z", "-d").split("\0"):
                if f:
                    dirty = True
                    (self.copy / f).unlink(missing_ok=True)
        else:
            shutil.copytree(self.repo, self.copy, symlinks=True)
        self.save(head=self.git("rev-parse", "HEAD").strip() if self.is_git() else None, dirty=dirty)
        self.detect()

    # -- what each language provides --------------------------------------
    def detect(self):
        """Choose versions and refuse repos this driver can't handle."""

    def canary(self):
        """Files for a package whose canary_test target must fail."""
        raise NotImplementedError

    def read_results(self, xml_files):
        raise NotImplementedError

    def module_of(self, label):
        """The part before :: in the names of this target's tests."""
        raise NotImplementedError

    def other_languages(self, files):
        count = {}
        for f in files:
            lang = OTHER.get(f.rpartition(".")[2])
            if lang and lang != self.LANG and not f.startswith("tools/bazelify/"):
                count[lang] = count.get(lang, 0) + 1
        return count

    # -- shared stages ---------------------------------------------------
    def _contents(self):
        """Generated files as text, to notice later hand edits."""
        return {f: (self.copy / f).read_text() for f in self.generated() if f != "MODULE.bazel.lock"}

    def _snapshot(self):
        return {str(p): p.read_text() for p in self.copy.rglob("BUILD.bazel") if "/bazel-" not in str(p)[len(str(self.copy)):][:7]}

    def test(self):
        shutil.rmtree(self.copy / "bazelify_canary", ignore_errors=True)
        before = self._snapshot()
        code, _ = self.sh("gazelle_again", "bazel", "run", "//:gazelle", ok="any")
        stable = code == 0 and before == self._snapshot()
        for f, text in self.canary().items():
            self.write(f"bazelify_canary/{f}", text)
        try:
            _, canary = self.sh("canary", "bazel", "test", "//bazelify_canary:canary_test", ok="any")
        finally:
            shutil.rmtree(self.copy / "bazelify_canary")
        print("  running every test under Bazel; a hung target takes up to 5 minutes to time out", flush=True)
        _, text = self.sh("bazel_tests", "bazel", "test", "-k", "//...", ok="any", timeout=7200)
        logs = self.copy / "bazel-testlogs"
        xml = [p for p in Path(os.path.realpath(logs)).rglob("test.xml") if "bazelify_canary" not in str(p)] if logs.exists() else []
        cases = self.read_results(xml)
        broken = set(re.findall(r"errors encountered while analyzing target '(//[^']+)'", text))
        broken |= set(re.findall(r"^Target (//\S+) failed to build", text, re.M))
        errors = []
        for m in re.finditer(r"^ERROR: (?:\S+BUILD\.bazel(?::\d+:\d+)?: )?(.+)", text, re.M):
            e = m[1].split(" defined by ")[0].strip()
            if not re.match(r"command succeeded|Build did NOT|Analysis of target|.*Testing? .* failed: \(Exit", e) and e not in errors:
                errors.append(e)
        bad = dict(re.findall(r"^(//\S+)\s+(?:\(cached\) )?(FAILED TO BUILD|NO STATUS|FAILED|TIMEOUT|FLAKY)\b", text, re.M))
        _, srcs = self.sh("query", "bazel", "query", "--keep_going", "--output=label", "labels(srcs, //...)", ok=(0, 3))
        covered = self.sources(srcs)
        lost = set()
        if broken:
            _, text = self.sh("query_broken", "bazel", "query", "--keep_going", "--output=label",
                              f"labels(srcs, set({' '.join(broken)}))", ok=(0, 3))
            lost = self.sources(text)
        self.save(bazel=cases, build_errors=errors[:20], bazel_bad_targets=bad, broken_files=sorted(lost), bad_modules={t: self.module_of(t) for t in bad}, covered=sorted(covered), stable=stable,
                  canary=bool(re.search(r"canary_test\s+FAILED in", canary)))
        self.sh("shutdown", "bazel", "shutdown", ok="any")
        print(f"  Bazel tests: {len(cases)} cases")

    def sources(self, labels):
        return {m[1] + ("/" if m[1] else "") + m[2]
                for m in re.finditer(r"^//([^:\s]*):(\S+)$", labels, re.M) if m[2].endswith(self.SUFFIX)}

    def generated(self):
        out = [f for f in COMMON + self.FIXED if (self.copy / f).exists()]
        for f in pygraph.Repo.walk(self.copy):
            if f.endswith("BUILD.bazel") or f.startswith("tools/bazelify/"):
                out.append(f)
        return sorted(set(out))

    def report(self):
        old, now = self.state.get("snapshot", {}), self._contents()
        self.save(generated=self.generated(), hand_edited=sorted(f for f in old.keys() | now.keys() if old.get(f) != now.get(f)))
        path = self.work / "REPORT.md"
        if path.exists():
            shutil.copy(path, self.work / "REPORT.previous.md")
        path.write_text(report.render(self.state, self.repo, self.copy, self.logs))
        (self.work / "FAILED_TESTS.txt").write_text(report.failed_tests(self.state))
        print(f"Report: {path}")

    # -- apply -----------------------------------------------------------
    def apply(self):
        if "generated" not in self.state:
            raise Stop("No finished dry run in this --work directory.")
        if self.is_git():
            if self.git("status", "--porcelain").strip():
                raise Stop("The repo has uncommitted changes. Commit or stash them, then redo the dry run.")
            if self.state["dirty"] or self.git("rev-parse", "HEAD").strip() != self.state["head"]:
                raise Stop("The repo has changed since the dry run. Run the dry run again.")
        clash = [f for f in self.state["generated"] if (self.repo / f).exists()]
        if clash:
            raise Stop("These files already exist and would be overwritten: " + ", ".join(clash))
        if self.is_git():
            self.git("switch", "-c", self.opts.branch)
        for f in self.state["generated"]:
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.copy / f, self.repo / f)
        ignore = self.repo / ".gitignore"
        old = ignore.read_text() if ignore.exists() else ""
        if "bazel-*" not in old:
            ignore.write_text(old + ("" if not old or old.endswith("\n") else "\n") + "/bazel-*\n")
        self.sh("apply_tests", "bazel", "test", "-k", "//...", cwd=self.repo, ok="any", timeout=7200)
        logs = Path(os.path.realpath(self.repo / "bazel-testlogs"))
        now = self.read_results(list(logs.rglob("test.xml")))
        self.sh("shutdown", "bazel", "shutdown", cwd=self.repo, ok="any")
        diff = [t for t in now.keys() | self.state["bazel"].keys()
                if now.get(t, ("missing",))[0] != self.state["bazel"].get(t, ["missing"])[0]]
        print(f"Applied {len(self.state['generated'])} files. {len(now)} test cases ran; {len(diff)} differ from the dry run.")
        for t in sorted(diff):
            print("  ", t, self.state["bazel"].get(t, ["missing"])[0], "->", now.get(t, ("missing",))[0])


def main(cls, doc, add_options=lambda ap: None):
    ap = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["dryrun", "apply"])
    ap.add_argument("repo")
    ap.add_argument("--work", required=True, help="directory outside the repo")
    ap.add_argument("--from", dest="start", choices=STAGES, default="prepare", help="resume a dry run at this stage")
    ap.add_argument("--test-timeout", type=int, default=30, help="minutes allowed for the native tests (default 30)")
    ap.add_argument("--branch", default="bazelify", help="branch that apply creates")
    add_options(ap)
    opts = ap.parse_args()
    try:
        run = cls(opts.repo, opts.work, opts)
        if opts.command == "apply":
            return run.apply()
        for stage in STAGES[STAGES.index(opts.start):]:
            print(f"[{stage}]", flush=True)
            getattr(run, stage)()
    except Stop as e:
        sys.exit(f"STOPPED: {e}")
