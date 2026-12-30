"""Import analysis for a Python repo, using the same rules Gazelle uses.

Every import becomes an edge, including imports inside functions and under
TYPE_CHECKING, because Gazelle turns those into deps too.
"""
import ast
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {"node_modules", "venv", "env", "__pycache__", "site-packages"}


def is_test(path):
    name = path.rpartition("/")[2]
    return name.startswith("test_") or name.endswith("_test.py")


def _parent(path):
    return path.rpartition("/")[0]


def _under(path, d):
    return path.startswith(d + "/")


def strongly_connected(graph):
    """Tarjan's algorithm, iterative so that deep import chains are safe."""
    index, low, stack, on_stack, out = {}, {}, [], set(), []
    for start in graph:
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, it = work[-1]
            for nxt in it:
                if nxt not in graph:
                    continue
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(graph[nxt]))))
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        group.append(member)
                        if member == node:
                            break
                    out.append(group)
    return out


class Repo:
    def __init__(self, path, skip=()):
        self.path = Path(path)
        self.unparsable = {}
        all_files = [f for f in self.walk(self.path) if not any(_under(f, d) for d in skip)]
        present = set(all_files)
        self.nested_projects = sorted({
            d for d in map(_parent, all_files)
            if d and (f"{d}/pyproject.toml" in present or f"{d}/setup.py" in present)})
        self.all_files = [f for f in all_files if not any(_under(f, d) for d in self.nested_projects)]
        py = [f for f in self.all_files if f.endswith(".py")]
        has_src = any(f.startswith("src/") for f in py) and "src/__init__.py" not in py
        self.roots = ["src", ""] if has_src else [""]
        self._analyse(py)
        self.fixture_dirs = self._fixtures(py)
        if self.fixture_dirs:
            self._analyse([f for f in py if not any(_under(f, d) for d in self.fixture_dirs)])
        mergeable = {f: self.edges[f] for f in self.files if not is_test(f) and not f.endswith("conftest.py")}
        self.cycles = [sorted(c) for c in strongly_connected(mergeable) if len(c) > 1]
        # Files that load modules by scanning a package. In a cycle, the merged target already covers them.
        merged = {f for c in self.cycles for f in c}
        self.scanners = [f for f in sorted(self._scans) if f in mergeable and f not in merged]

    @staticmethod
    def walk(path):
        out = []
        for d, dirs, files in os.walk(path):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith((".", "bazel-"))
                             and not (Path(d) / x).is_symlink())
            rel = os.path.relpath(d, path).replace(os.sep, "/")
            out += [f if rel == "." else f"{rel}/{f}" for f in sorted(files)]
        return out

    def root_of(self, f):
        return next(r for r in self.roots if not r or _under(f, r))

    def _module(self, f):
        root = self.root_of(f)
        m = (f[len(root) + 1:] if root else f)[:-3].replace("/", ".")
        return m[:-9] if m.endswith(".__init__") else m

    def _analyse(self, py):
        self.files = py
        self.module_of = {f: self._module(f) for f in py}
        self.by_module = {m: f for f, m in self.module_of.items()}
        self.edges, self._names, self._scans = {}, {}, set()
        for f in py:
            local, names = set(), set()
            for name in self._imports(f):
                target = self._resolve(name)
                if target is None:
                    names.add(name)
                elif target != f:
                    local.add(target)
            scanned = self._scanned(f) - {f}
            if scanned:
                self._scans.add(f)
            self.edges[f], self._names[f] = local | scanned, names

    def _scanned(self, f):
        """Modules this file loads through pkgutil and a package's __path__."""
        text = (self.path / f).read_bytes()
        if b"__path__" not in text or not re.search(rb"iter_modules|walk_packages", text):
            return set()
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return set()
        nodes = list(ast.walk(tree))
        calls = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in nodes if isinstance(n, ast.Call)}
        if not calls & {"iter_modules", "walk_packages"}:
            return set()
        alias = {}
        for n in nodes:
            if isinstance(n, ast.Import):
                alias.update({a.asname: a.name for a in n.names if a.asname})
            elif isinstance(n, ast.ImportFrom):
                base = self._base(f, n)
                alias.update({a.asname or a.name: f"{base}.{a.name}".strip(".") for a in n.names})
        packages = set()
        for n in nodes:
            if isinstance(n, ast.Attribute) and n.attr == "__path__":
                first, dot, rest = ast.unparse(n.value).partition(".")
                packages.add(alias.get(first, first) + dot + rest)
            elif isinstance(n, ast.Name) and n.id == "__path__" and f.endswith("__init__.py"):
                packages.add(self.module_of[f])
        out = set()
        for p in packages:
            init = self.by_module.get(p, "")
            if not init.endswith("__init__.py"):
                continue
            for other in self.files:
                rest = other[len(_parent(init)) + 1:] if _under(other, _parent(init)) else ""
                direct = "/" not in rest or (rest.count("/") == 1 and rest.endswith("/__init__.py"))
                if rest and other != init and not is_test(other) and not rest.endswith("conftest.py") and (direct or "walk_packages" in calls):
                    out.add(other)
        return out

    def _base(self, f, n):
        """The absolute module that a `from ... import` names."""
        if not n.level:
            return n.module or ""
        package = self.module_of[f] if f.endswith("__init__.py") else self.module_of[f].rpartition(".")[0]
        parts = package.split(".")
        parts = parts[:len(parts) - (n.level - 1)]
        return ".".join([p for p in parts if p] + ([n.module] if n.module else []))

    def _resolve(self, name):
        while name:
            if name in self.by_module:
                return self.by_module[name]
            name = name.rpartition(".")[0]
        return None

    def _imports(self, f):
        try:
            tree = ast.parse((self.path / f).read_bytes())
        except (SyntaxError, ValueError) as e:
            self.unparsable[f] = str(e)
            return
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                yield from (a.name for a in n.names)
            elif isinstance(n, ast.ImportFrom):
                base = self._base(f, n)
                yield from (base if a.name == "*" else f"{base}.{a.name}".strip(".") for a in n.names)

    def _fixtures(self, py):
        """Directories below tests that hold no tests and that nothing imports.

        Tests load these by path or by editing sys.path, so they are data.
        """
        test_dirs = {_parent(f) for f in py if is_test(f) or f.endswith("conftest.py")} - {""}
        out = []
        for d in sorted({_parent(f) for f in self.all_files}):
            parts = d.split("/")
            for i in range(1, len(parts) + 1):
                top = "/".join(parts[:i])
                if any(_under(top, x) for x in out) or top in out:
                    break
                if top in test_dirs or not any(_under(top, t) for t in test_dirs):
                    continue
                inside = [f for f in py if _under(f, top)]
                if any(is_test(f) or f.endswith("conftest.py") for f in inside):
                    continue
                if any(t in inside for f in py if f not in inside for t in self.edges[f]):
                    continue
                out.append(top)
                break
        return out

    def external(self, files, mapping):
        """Return (wheels, unresolved names) for imports that are not local or stdlib."""
        found, missing = set(), set()
        for f in files:
            for name in self._names[f]:
                if name.split(".")[0] in sys.stdlib_module_names:
                    continue
                prefix = name
                while prefix and prefix not in mapping:
                    prefix = prefix.rpartition(".")[0]
                found.add(mapping[prefix]) if prefix else missing.add(name)
        return found, missing


def read_manifest(path):
    """Import name -> wheel, spelled the way pip.parse names its packages."""
    out = {}
    for line in Path(path).read_text().splitlines():
        m = re.match(r"    (\S+): (\S+)$", line)
        if m:
            out[m[1]] = re.sub(r"[-_.]+", "_", m[2]).lower()
    return out
