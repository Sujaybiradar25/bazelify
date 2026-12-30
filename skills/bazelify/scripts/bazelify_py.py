#!/usr/bin/env python3
"""Dry-run a Python repo's conversion to Bazel in a copy, then apply it on request.

  bazelify_py.py dryrun REPO --work DIR [--from STAGE]
  bazelify_py.py apply  REPO --work DIR

`dryrun` never writes to REPO. Logs, state and the report go to DIR.
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import driver
import pydeps
import pygraph
import results
from driver import HERE, VERSIONS, Stop, copy_without_bazel

CONFIG = ["pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"]


def pytest_plugins(site_packages):
    """Wheels that extend pytest. Nothing imports them, so Gazelle can't add them."""
    return sorted(re.sub(r"[-_.]+", "_", p.parent.name.split("-")[0]).lower()
                  for p in Path(site_packages).glob("*.dist-info/entry_points.txt") if "[pytest11]" in p.read_text())


class Run(driver.Driver):
    LANG, SUFFIX = "Python", ".py"
    FIXED = ["gazelle_python.yaml", "requirements_bazel.txt"]

    @property
    def installer(self):
        if self.opts.installer == "uv" and not shutil.which("uv"):
            raise Stop("uv isn't installed. Install it, or use --installer pip.")
        return self.opts.installer or ("uv" if shutil.which("uv") else "pip")

    def detect(self):
        py = self.opts.python.removeprefix("python") if self.opts.python else self._python()
        self.save(lang="Python", python=py, runtime=f"Python {py}")

    def canary(self):
        return {"test_canary.py": "def test_canary():\n    assert False\n",
                "BUILD.bazel": 'load("//tools/bazelify:pytest.bzl", "pytest_test")\n\n'
                               'pytest_test(\n    name = "canary_test",\n    srcs = ["test_canary.py"],\n)\n'}

    def read_results(self, xml_files):
        return results.parse_junit(xml_files)

    def module_of(self, label):
        return label.lstrip("/").replace("/", ".").replace(":", ".").strip(".")

    def _pyproject(self):
        p = self.copy / "pyproject.toml"
        return tomllib.loads(p.read_text()) if p.exists() else {}

    def _python(self):
        spec = pydeps.python_spec(self.copy, self._pyproject())
        allowed = [f"3.{m}" for m in (12, 13, 14, 11, 10, 9) if pydeps.allows(spec, m)]
        if self.installer == "uv":  # downloads any version it needs
            if allowed:
                return allowed[0]
            raise Stop(f"This project needs Python {spec}, and this script picks from 3.9 to 3.14. Choose one with --python.")
        for py in allowed:
            if shutil.which(f"python{py}"):
                return py
        raise Stop(f"pip needs a Python this project allows ({spec or 'any from 3.9'}), and none was found as python3.X on PATH. "
                   "Install one, or install uv, which downloads Python itself.")

    def _groups(self, pp):
        have = pp.get("dependency-groups", {})
        if not self.opts.groups:
            return [g for g in have if re.fullmatch(r"tests?|testing|dev", g)]
        groups = [g.strip() for g in self.opts.groups.split(",") if g.strip()]
        missing = [g for g in groups if g not in have]
        if missing:
            raise Stop(f"No dependency group named {', '.join(missing)}. This repo has: {', '.join(have) or 'none'}.")
        return groups

    def _lock(self, install):
        """Pin every package the tests need. Returns the paths of local projects, which are not pinned."""
        out, pp = self.copy / "requirements_bazel.txt", self._pyproject()
        # Resolve in a throwaway copy: requirements files get tidied, and building metadata leaves files behind.
        src = self.work / "lock_src"
        shutil.rmtree(src, ignore_errors=True)
        copy_without_bazel(self.copy, src)
        out.unlink(missing_ok=True)
        (src / out.name).unlink(missing_ok=True)
        try:
            how, text, local, index = self._resolve(src, pp)
            system = f" on {platform.system()} {platform.machine()}" if self.installer == "pip" else ""
            head = f"# Pinned by bazelify using {self.installer}, for Python {self.state['python']}{system}.\n"
            public = pydeps.strip_logins("".join(o + "\n" for o in index))
            if local:
                how += "; left out local projects: " + ", ".join(local)
            if index:
                how += "; uses the package indexes in the requirements files"
            if public != "".join(o + "\n" for o in index):
                how += ", without their logins, so Bazel needs those in `~/.netrc`"
            out.write_text(head + public + pydeps.strip_logins(text))
            self.save(lock=how)
            # The native install may use the logins. Bazel's file never holds them.
            full = self.work / "install.txt"
            try:
                full.write_text("".join(o + "\n" for o in index) + text)
                self.sh("install", *install, "-r", full, cwd=self.copy)
            finally:
                full.unlink(missing_ok=True)
            return local
        finally:
            shutil.rmtree(src, ignore_errors=True)

    def _resolve(self, src, pp):
        """(how it was done, pinned requirements, local projects, index options)"""
        groups, main = self._groups(pp), pydeps.project_file(src, pp)
        group_flags = [x for g in groups for x in ("--group", g)]
        optional = pp.get("project", {}).get("optional-dependencies", {})
        extras = [] if self.opts.no_extras else [e for e in optional if not pydeps.SKIP.search(e)]
        locked = (src / "uv.lock").exists() and main == "pyproject.toml"
        if locked and self.installer == "uv":
            text = self._uv(src, "lock", "export", "--frozen", *(x for e in extras for x in ("--extra", e)), "--no-default-groups", *group_flags,
                            "--no-emit-workspace", "--no-hashes")
            return self._uv_finish(src, text, "exported from uv.lock", [])
        # uv.lock already covers what the requirements files list, and they may be out of date.
        files = [] if locked else sorted({str(p.relative_to(src)) for g in ("requirements*.txt", "*requirements.txt", "requirements/*.txt")
                                          for p in src.glob(g) if not pydeps.SKIP.search(p.name) and "constraint" not in p.name})
        found = pydeps.tidy_requirements(src, files)
        if not main and found.itself and (src / "pyproject.toml").exists():
            main = "pyproject.toml"  # for example a Poetry project that its requirements file installs
        if not (main or files or groups):
            raise Stop("No dependency list found. This script reads uv.lock, [project] or [dependency-groups] in pyproject.toml, setup.py, setup.cfg, "
                       "requirements*.txt and requirements/*.txt. For Poetry, Pipenv or other files, export a requirements.txt into a copy of the repo and convert that.")
        # Extras of these projects are only known once their metadata is built.
        hidden = main and (main != "pyproject.toml" or "optional-dependencies" in pp.get("project", {}).get("dynamic", []))
        if not hidden:
            wanted = {pydeps.norm(e) for e in found.extras}
            extras += [e for e in optional if pydeps.norm(e) in wanted and e not in extras]
        how = " from " + ", ".join(dict.fromkeys(([main] if main else []) + files + (["dependency groups"] if groups else [])))
        if self.installer == "uv":
            own = pydeps.norm(pp.get("project", {}).get("name", ""))
            args = [main] if main else []
            if own and any(pydeps._name(r) == own for r in pydeps.group_requirements(pp, groups)):
                (src / "bazelify_self.in").write_text("-e .\n")  # or uv takes that name from the index
                args.append("bazelify_self.in")
            text = self._uv(src, "lock", "pip", "compile", "--universal", "--python-version", self.state["python"],
                            *(["--all-extras"] if hidden and not self.opts.no_extras else [x for e in extras for x in ("--extra", e)] if main else []),
                            *group_flags, *args, *files)
            return self._uv_finish(src, text, "newly resolved" + how + "; versions may differ from what you use today", found.index)
        return self._pip(src, pp, main, hidden, extras, groups, files, found, locked, how)

    def _uv(self, src, log, *args):
        out = self.work / "uv_lock.txt"
        self.sh(log, "uv", *args, "--no-header", "-o", out, cwd=src)
        text = out.read_text()
        out.unlink()  # can hold logins from dependency URLs
        return text

    def _uv_finish(self, src, text, how, index):
        text, local = pydeps.drop_local(text)
        if not re.search(r"^pytest==", text, re.M):
            (src / "bazelify_pins.txt").write_text(text)
            (src / "bazelify_extra.in").write_text("pytest\n")
            text = self._uv(src, "lock_pytest", "pip", "compile", "--universal", "--python-version", self.state["python"], "bazelify_pins.txt", "bazelify_extra.in")
            how += "; pytest added"
        return how, text, self._relative(src, local), index

    @staticmethod
    def _relative(src, paths):
        """Local projects as paths from the repo root, without the repo itself."""
        rel = [os.path.relpath((src / re.sub(r"^file:(//)?", "", p)).resolve(), src.resolve()) for p in paths]
        return [r for r in dict.fromkeys(rel) if r != "."]

    def _pip_report(self, src, log, *args):
        path = self.work / "pip_report.json"
        self.sh(log, self.work / "venv/bin/python", "-m", "pip", "install", "--no-input", "--dry-run", "--ignore-installed", "--quiet",
                "--report", path, *args, cwd=src)
        report = json.loads(path.read_text())
        path.unlink()  # download URLs can hold index credentials
        return report

    def _pip(self, src, pp, main, hidden, extras, groups, files, found, locked, how):
        args = []
        if main:
            if main == "pyproject.toml" and "build-system" not in pp and "setuptools" not in pp.get("tool", {}) and not (src / "setup.py").exists():
                # An app that is never built. Stop setuptools from failing over which folders to package.
                with open(src / "pyproject.toml", "a") as f:
                    f.write("\n[tool.setuptools]\npy-modules = []\n")
            if hidden:
                provided = [] if self.opts.no_extras else self._pip_report(src, "extras", "--no-deps", ".")["install"][0]["metadata"].get("provides_extra", [])
                extras = sorted({e for e in provided if not pydeps.SKIP.search(e)} | found.extras)
            args.append(".[" + ",".join(extras) + "]" if extras else ".")
        args += pydeps.uv_sources(pp, extras, groups)
        args += [x for f in files for x in ("-r", f)] + [x for g in groups for x in ("--group", g)]
        how = "newly resolved by pip" + how
        if locked:
            (src / "bazelify_constraints.txt").write_text("\n".join(pydeps.uv_lock_constraints((src / "uv.lock").read_text())) + "\n")
            args += ["-c", "bazelify_constraints.txt"]
            how += ", using the versions in uv.lock"
        else:
            how += "; versions may differ from what you use today"
        pins, local = pydeps.pip_pins(self._pip_report(src, "lock", *args))
        if not any(re.match(r"pytest( @|==)", p, re.I) for p in pins):
            pins, local = pydeps.pip_pins(self._pip_report(src, "lock_pytest", *args, "pytest"))
            how += "; pytest added"
        how += f"; for {platform.system()} {platform.machine()} only, so other platforms may need more packages"
        return how, pydeps.restore_logins("".join(p + "\n" for p in pins), found.logins), self._relative(src, local), found.index

    def baseline(self):
        venv, native = self.work / "venv", self.work / "native"
        py = venv / "bin/python"
        if self.opts.python:
            self.detect()
        shutil.rmtree(native, ignore_errors=True)
        copy_without_bazel(self.copy, native)
        (native / "requirements_bazel.txt").unlink(missing_ok=True)
        if self.installer == "uv":
            self.sh("venv", "uv", "venv", "--clear", "--python", self.state["python"], venv)
            install = ["uv", "pip", "install", "--python", py]
        else:
            python = shutil.which(f"python{self.state['python']}")
            if not python:
                raise Stop(f"python{self.state['python']} isn't on PATH. Install it, pass --python with a version you have, or install uv.")
            self.sh("venv", python, "-m", "venv", "--clear", venv)
            install = [py, "-m", "pip", "install", "--no-input"]
            self.sh("upgrade_pip", *install, "--upgrade", "pip>=25.1")  # the first with --group
        local = self._lock(install)
        if local:
            self.sh("install_local", *install, "--no-deps", *(native / p for p in local), ok="any")
        plugins = pytest_plugins(next(venv.glob("lib/python*/site-packages")))
        installed, dist = False, None
        if any((native / f).exists() for f in ("pyproject.toml", "setup.py", "setup.cfg")):
            before = {p.name for p in venv.glob("lib/python*/site-packages/*.dist-info")}
            code, _ = self.sh("install_project", *install, "--no-deps", native, ok="any")
            installed = code == 0
            new = [p for p in venv.glob("lib/python*/site-packages/*.dist-info") if p.name not in before]
            if new:
                dist = self.work / "dist_info" / new[0].name
                shutil.rmtree(dist.parent, ignore_errors=True)
                dist.mkdir(parents=True)
                for f in ("METADATA", "entry_points.txt", "top_level.txt"):
                    if (new[0] / f).exists():
                        shutil.copy(new[0] / f, dist / f)
        xml = self.work / "native.xml"
        xml.unlink(missing_ok=True)
        env = {} if installed else {"PYTHONPATH": f"{native / 'src'}{os.pathsep}{native}"}
        code, text = self.sh("native_tests", py, "-m", "pytest", "-p", "no:cacheprovider", "--continue-on-collection-errors", f"--junitxml={xml}",
                             cwd=native, ok="any", env=env, timeout=self.opts.test_timeout * 60)
        cases = results.parse_junit([xml])
        self.save(plugins=plugins, native=cases, native_exit=code, installed=installed, dist_info=str(dist) if dist else None)
        print(f"  native tests: {len(cases)} cases, exit {code}")
        if not cases:
            print("  WARNING: no native results, so Bazel results can't be compared. See logs/native_tests.log")

    def setup(self):
        if "plugins" not in self.state:
            raise Stop("This work directory has no baseline from this version of the script. Rerun with --from baseline.")
        v, py = VERSIONS, self.state["python"]
        name = re.sub(r"[^a-z0-9_]", "_", self.repo.name.lower()).strip("_") or "repo"
        name = name if name[0].isalpha() else "m_" + name
        self.write(".bazelversion", v["bazel"] + "\n")
        self.write(".bazelrc", "test --test_output=errors\n")
        self.write("MODULE.bazel", f'''module(name = "{name}")

bazel_dep(name = "aspect_gazelle_prebuilt", version = "{v['aspect_gazelle_prebuilt']}")
bazel_dep(name = "rules_python", version = "{v['rules_python']}")
bazel_dep(name = "rules_python_gazelle_plugin", version = "{v['rules_python_gazelle_plugin']}")

python = use_extension("@rules_python//python/extensions:python.bzl", "python")
python.toolchain(
    is_default = True,
    python_version = "{py}",
)

# Without this, Bazel invents empty __init__.py files that can hide missing ones.
config = use_extension("@rules_python//python/extensions:config.bzl", "config")
config.explicit_init_py(default = True)

pip = use_extension("@rules_python//python/extensions:pip.bzl", "pip")
pip.parse(
    hub_name = "pip",
    python_version = "{py}",
    requirements_lock = "//:requirements_bazel.txt",
)
use_repo(pip, "pip")
''')
        self.write("gazelle_python.yaml", "")
        tools = "tools/bazelify"
        for f in ("pytest.bzl", "pytest_main.py"):
            self.write(f"{tools}/{f}", (HERE / f).read_text())
        self.write(f"{tools}/plugins.bzl", '"""Pytest plugins from requirements_bazel.txt. Nothing imports them, so every test lists them."""\n\n'
                   f"PYTEST_PLUGINS = {json.dumps([f'@pip//{p}' for p in self.state['plugins']])}\n")
        if self.state.get("dist_info"):
            shutil.copytree(self.state["dist_info"], self.copy / tools / Path(self.state["dist_info"]).name, dirs_exist_ok=True)
        self._layout(ignored=[], mapping={})
        self.sh("manifest", "bazel", "run", "//:gazelle_python_manifest.update")

    def _layout(self, ignored, mapping):
        """Write every BUILD file that Gazelle needs to start from."""
        for p in self.copy.rglob("BUILD.bazel"):
            if not p.is_symlink() and "bazel-" not in str(p.relative_to(self.copy)).split("/")[0]:
                p.unlink()
        g = pygraph.Repo(self.copy, skip=["tools/bazelify"])
        directives, rules = defaultdict(list), defaultdict(list)
        label = {f: f"//{f.rpartition('/')[0]}:{f.rpartition('/')[2][:-3]}" for f in g.files}
        merged = []
        for i, cycle in enumerate(g.cycles):
            parent = os.path.commonpath([os.path.dirname(f) or "." for f in cycle]).strip(".") if all(
                "/" in f for f in cycle) else ""
            target = f"{parent.rpartition('/')[2] or 'root'}_cycle{i}"
            for f in cycle:
                label[f] = f"//{parent}:{target}"
            merged.append((parent, target, cycle))
        merged += [(f.rpartition("/")[0], label[f].rpartition(":")[2], [f]) for f in g.scanners]
        written = {f for _, _, c in merged for f in c}
        for parent, target, cycle in merged:
            wheels, missing = g.external(cycle, mapping)
            # Gazelle makes no target for an empty __init__.py. Tests get those files as data.
            deps = {label[t] for f in cycle for t in g.edges[f]
                    if not (t.endswith("__init__.py") and t not in written and (self.copy / t).stat().st_size == 0)} - {f"//{parent}:{target}"}
            deps |= {f"@pip//{w}" for w in wheels}
            away = defaultdict(list)
            srcs = []
            for f in cycle:
                d, _, base = f.rpartition("/")
                directives[d].append(f"# gazelle:exclude {base}")
                srcs.append(base if d == parent else f"//{d}:{base}")
                if d != parent:
                    away[d].append(base)
            for d, names in away.items():
                rules[d].append(f"exports_files({json.dumps(names)}, visibility = [\"//{parent}:__pkg__\"])")
            root = g.root_of(cycle[0])
            rules[parent].append(
                ("# These files import each other, so Bazel needs them in one target.\n# keep\n" if len(cycle) > 1 else
                 "# This file loads modules by scanning a package, so its deps list every module there. Add new ones by hand.\n# keep\n") +
                f'py_library(\n    name = "{target}",\n    srcs = {json.dumps(srcs)},\n'
                f'    imports = ["{os.path.relpath(root or ".", parent or ".")}"],\n'
                f'    visibility = ["//:__subpackages__"],\n    deps = {json.dumps(sorted(deps))},\n)')
        # Files that are not Python, grouped by the nearest directory that will be a package.
        package_dirs = {f.rpartition("/")[0] for f in g.files} - {""}
        # On a case-insensitive disk Bazel reads a script named "build" as a BUILD file, unless BUILD.bazel exists.
        shadow = {f.rpartition("/")[0] for f in g.all_files if f.rpartition("/")[2].lower() == "build"} - {""}
        package_dirs |= shadow
        groups = defaultdict(set)
        for f in g.all_files:
            d = f.rpartition("/")[0]
            if f in label or f.startswith("tools/bazelify/"):
                continue
            while d and d not in package_dirs:
                d = d.rpartition("/")[0]
            if d and not f.endswith("/BUILD.bazel"):
                groups[d].add(f)
        # Gazelle makes no target for an empty __init__.py, and nothing depends on a test
        # directory's one, yet relative imports fail without them.
        test_dirs = {f.rpartition("/")[0] for f in g.files if pygraph.is_test(f)}
        markers = {d for d in package_dirs if f"{d}/__init__.py" in label
                   and (d in test_dirs or (self.copy / d / "__init__.py").stat().st_size == 0)}
        for d in markers:
            groups[d].add(f"{d}/__init__.py")
        for d in groups:
            fixtures = [x[len(d) + 1:] + "/**" for x in g.fixture_dirs if x.startswith(d + "/")]
            skip = json.dumps(["**/*.py", "**/*.pyc", "BUILD.bazel"] + fixtures)
            text = f'glob(["**"], allow_empty = True, exclude = {skip})'
            if fixtures:
                text += f' + glob({json.dumps(fixtures)}, exclude = ["**/*.pyc"])'
            if d in markers:
                text += ' + ["__init__.py"]'
            rules[d].append(f'filegroup(\n    name = "bazelify_data",\n    srcs = {text},\n    visibility = ["//tools/bazelify:__pkg__"],\n)')
        if "src" in g.roots:
            directives["src"] += ["# gazelle:python_root", "# gazelle:python_default_visibility //:__subpackages__"]
        resolves, in_cycle = [], {x for _, _, c in merged for x in c}
        for f, m in sorted(g.module_of.items(), key=lambda x: x[1]):
            names = []
            if f in in_cycle:
                names.append(m)
            if g.root_of(f):  # Gazelle resolves relative imports from the repo root, not the source root
                names.append(f"{g.root_of(f)}.{m}")
            resolves += [f"# gazelle:resolve py {n} {label[f]}" for n in names]
        config = [f for f in CONFIG if (self.copy / f).exists()]
        directives[""] = [
            "# gazelle:python_generation_mode file", "# gazelle:python_root",
            "# gazelle:python_default_visibility //:__subpackages__",
            "# gazelle:python_experimental_allow_relative_imports true",
            "# gazelle:map_kind py_test pytest_test //tools/bazelify:pytest.bzl",
            "# gazelle:exclude tools/bazelify",
            *[f"# gazelle:exclude {d}" for d in g.fixture_dirs + g.nested_projects],
            *([f"# gazelle:python_ignore_dependencies {','.join(ignored)}"] if ignored else []),
            *resolves, *directives[""]]
        rules[""] = [
            'load("@aspect_gazelle_prebuilt//:def.bzl", "aspect_gazelle")',
            'load("@pip//:requirements.bzl", "all_whl_requirements")',
            'load("@rules_python_gazelle_plugin//manifest:defs.bzl", "gazelle_python_manifest")',
            'load("@rules_python_gazelle_plugin//modules_mapping:def.bzl", "modules_mapping")',
            f"filegroup(\n    name = \"bazelify_config\",\n    srcs = {json.dumps(config)},\n    visibility = [\"//tools/bazelify:__pkg__\"],\n)",
            'aspect_gazelle(\n    name = "gazelle",\n    languages = ["python"],\n    with_check = True,\n)',
            'modules_mapping(\n    name = "modules_map",\n    wheels = all_whl_requirements,\n)',
            'gazelle_python_manifest(\n    name = "gazelle_python_manifest",\n    modules_mapping = ":modules_map",\n'
            '    pip_repository_name = "pip",\n    requirements = "//:requirements_bazel.txt",\n)',
            *rules[""]]
        data = ["//:bazelify_config"] + [f"//{d}:bazelify_data" for d in sorted(groups)]
        rules["tools/bazelify"] = [
            'exports_files(["plugins.bzl", "pytest.bzl", "pytest_main.py"], visibility = ["//:__subpackages__"])',
            f'# Non-Python files and test fixtures, given to every test.\nfilegroup(\n    name = "data",\n    srcs = {json.dumps(data)},\n    visibility = ["//:__subpackages__"],\n)',
            '# Lets importlib.metadata find this project, as if it were installed.\npy_library(\n    name = "dist_info",\n'
            '    data = glob(["*.dist-info/**"], allow_empty = True),\n    imports = ["."],\n    visibility = ["//:__subpackages__"],\n)']
        for d in set(directives) | set(rules):
            body = "\n\n".join(rules[d])
            if "py_library(" in body:
                body = 'load("@rules_python//python:defs.bzl", "py_library")\n\n' + body
            self.write(f"{d}/BUILD.bazel" if d else "BUILD.bazel", "\n".join(directives[d]) + "\n\n" + body + "\n")
        skip = g.nested_projects + [d for d in (".venv", "venv", ".tox", ".nox", "node_modules") if (self.copy / d).exists()]
        self.write(".bazelignore", "".join(d + "\n" for d in skip))
        if shutil.which("buildifier"):
            subprocess.run(["buildifier", *[str(self.copy / d / "BUILD.bazel") for d in set(directives) | set(rules)]], check=False)
        decisions = ["**Non-Python files and test data are given to every test**, so changing one reruns all tests."]
        if g.scanners:
            decisions.append("**Plugins found by scanning a folder are listed as dependencies** of " + ", ".join(f"`{f}`" for f in g.scanners)
                             + ". Add new plugins to that target by hand.")
        self.save(decisions=decisions,
                  other_languages=self.other_languages(g.all_files), cycles=g.cycles, scanners=g.scanners, fixtures=g.fixture_dirs, nested=g.nested_projects, unparsable=g.unparsable,
                  files=g.files, files_total=len([f for f in pygraph.Repo.walk(self.copy) if f.endswith(".py") and not f.startswith("tools/bazelify/")]))

    def generate(self):
        mapping = pygraph.read_manifest(self.copy / "gazelle_python.yaml")
        ignored = {}
        for _ in range(6):
            self._layout(sorted(ignored), mapping)
            code, text = self.sh("gazelle", "bazel", "run", "//:gazelle", ok="any")
            if code == 0:
                break
            new = {}
            for m in re.finditer(r'^"(.+?)", line \d+: "(.+?)" is an invalid dependency', text, re.M):
                if m[2] not in ignored:
                    new.setdefault(m[2], m[1])
            if not new:
                raise Stop(f"Gazelle failed for a reason other than unresolved imports. Log: {self.logs / 'gazelle.log'}\n"
                           + "\n".join(text.splitlines()[-25:]))
            ignored.update(new)
        else:
            raise Stop("Gazelle still has unresolved imports after 6 rounds. Log: logs/gazelle.log")
        _, missing = pygraph.Repo(self.copy, skip=["tools/bazelify"]).external([f for c in self.state["cycles"] + [self.state["scanners"]] for f in c], mapping)
        names = set(ignored)
        longest = {n: f for n, f in ignored.items() if not any(o.startswith(n + ".") for o in names)}
        longest.update({n: "(in a merged cycle)" for n in missing if n not in longest})
        self.save(ignored=longest, snapshot=self._contents())


def options(ap):
    ap.add_argument("--python", help="Python version, such as 3.12")
    ap.add_argument("--groups", help="comma-separated dependency groups needed by the tests")
    ap.add_argument("--installer", choices=["uv", "pip"], help="installs the native test environment (default: uv if present, else pip)")
    ap.add_argument("--no-extras", action="store_true", help="leave out optional dependencies")


if __name__ == "__main__":
    driver.main(Run, __doc__, options)
