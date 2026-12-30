import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import pygraph


def make(files):
    d = Path(tempfile.mkdtemp())
    for name, text in files.items():
        p = d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return d


class Cycles(unittest.TestCase):
    def cycles(self, files):
        return [sorted(c) for c in pygraph.Repo(make(files)).cycles]

    def test_directory_only_cycle_is_not_a_cycle(self):
        self.assertEqual(self.cycles({
            "a/x.py": "from b import y", "a/w.py": "",
            "b/y.py": "", "b/z.py": "from a import w"}), [])

    def test_lazy_typing_and_relative_imports_count(self):
        self.assertEqual(self.cycles({
            "src/p/__init__.py": "",
            "src/p/a.py": "def f():\n    from .b import g",
            "src/p/b.py": "import typing as t\nif t.TYPE_CHECKING:\n    from .c import h",
            "src/p/c.py": "from p import a"}),
            [["src/p/a.py", "src/p/b.py", "src/p/c.py"]])

    def test_long_chain_does_not_hit_recursion_limit(self):
        n = 3000
        files = {f"p/m{i}.py": f"import p.m{(i + 1) % n}" for i in range(n)}
        self.assertEqual([len(c) for c in self.cycles(files)], [n])

    def test_test_files_are_never_merged(self):
        self.assertEqual(self.cycles({
            "test_a.py": "import helper", "helper.py": "import test_a"}), [])


class Scans(unittest.TestCase):
    """Plugins loaded with pkgutil from a package's folder are dependencies that no import shows."""
    FILES = {"p/__init__.py": "", "p/plug/__init__.py": "", "p/plug/a.py": "", "p/plug/test_a.py": "", "p/plug/sub/__init__.py": "", "p/plug/sub/b.py": ""}

    def scan(self, text, extra=()):
        return pygraph.Repo(make({**self.FILES, "p/main.py": text, **dict(extra)}))

    def test_iter_modules_finds_direct_children(self):
        for text in ("import pkgutil\nfrom p import plug\npkgutil.iter_modules(plug.__path__)",
                     "import pkgutil\nimport p.plug\npkgutil.iter_modules(p.plug.__path__)",
                     "from pkgutil import iter_modules\nfrom . import plug as x\npath = x.__path__\niter_modules(path)"):
            r = self.scan(text)
            self.assertEqual(r.edges["p/main.py"], {"p/plug/__init__.py", "p/plug/a.py", "p/plug/sub/__init__.py"}, text)
            self.assertEqual(r.scanners, ["p/main.py"])

    def test_walk_packages_goes_deeper(self):
        r = self.scan("import pkgutil\nfrom p import plug\npkgutil.walk_packages(plug.__path__)")
        self.assertIn("p/plug/sub/b.py", r.edges["p/main.py"])

    def test_a_package_can_scan_itself(self):
        r = self.scan("", {"p/plug/__init__.py": "import pkgutil\nlist(pkgutil.iter_modules(__path__))"}.items())
        self.assertEqual(r.edges["p/plug/__init__.py"], {"p/plug/a.py", "p/plug/sub/__init__.py"})

    def test_plugins_that_import_the_scanner_form_a_cycle(self):
        r = self.scan("import pkgutil\nfrom p import plug\npkgutil.iter_modules(plug.__path__)", {"p/plug/a.py": "import p.main"}.items())
        self.assertEqual((r.cycles, r.scanners), ([["p/main.py", "p/plug/a.py"]], []))

    def test_path_without_a_scan_is_ignored(self):
        self.assertEqual(self.scan("from p import plug\nprint(plug.__path__)").edges["p/main.py"], {"p/plug/__init__.py"})


class Layout(unittest.TestCase):
    def test_src_layout_module_names(self):
        r = pygraph.Repo(make({"src/p/a.py": "", "tests/test_a.py": "import p.a"}))
        self.assertEqual(r.roots, ["src", ""])
        self.assertEqual(r.module_of["src/p/a.py"], "p.a")
        self.assertEqual(r.edges["tests/test_a.py"], {"src/p/a.py"})

    def test_src_that_is_itself_a_package_is_not_a_root(self):
        r = pygraph.Repo(make({"src/__init__.py": "", "src/a.py": ""}))
        self.assertEqual(r.roots, [""])
        self.assertEqual(r.module_of["src/a.py"], "src.a")

    def test_fixture_dirs_are_data_but_imported_helpers_are_not(self):
        r = pygraph.Repo(make({
            "tests/conftest.py": "", "tests/test_a.py": "import tests.helpers.h",
            "tests/helpers/h.py": "", "tests/apps/one/app.py": "", "tests/apps/x.html": ""}))
        self.assertEqual(r.fixture_dirs, ["tests/apps"])
        self.assertNotIn("tests/apps/one/app.py", r.files)

    def test_nested_project_is_separate(self):
        r = pygraph.Repo(make({"p.py": "", "pyproject.toml": "",
                               "examples/t/pyproject.toml": "", "examples/t/q.py": ""}))
        self.assertEqual(r.nested_projects, ["examples/t"])
        self.assertEqual(list(r.files), ["p.py"])

    def test_syntax_error_is_reported_not_fatal(self):
        r = pygraph.Repo(make({"a.py": "print 'x'", "b.py": ""}))
        self.assertEqual(list(r.unparsable), ["a.py"])


class External(unittest.TestCase):
    def test_longest_prefix_and_leftovers(self):
        r = pygraph.Repo(make({"a.py": "import os, yaml.nodes\nfrom google.cloud import storage\nimport nope.x"}))
        found, missing = r.external(["a.py"], {"yaml": "pyyaml", "google.cloud.storage": "google_cloud_storage"})
        self.assertEqual(found, {"pyyaml", "google_cloud_storage"})
        self.assertEqual(missing, {"nope.x"})

    def test_wheel_names_match_the_labels_pip_parse_creates(self):
        d = make({"m.yaml": "manifest:\n  modules_mapping:\n    markupsafe: MarkupSafe\n    zope.a: zope.interface-x\n"})
        self.assertEqual(pygraph.read_manifest(d / "m.yaml"),
                         {"markupsafe": "markupsafe", "zope.a": "zope_interface_x"})


if __name__ == "__main__":
    unittest.main()
