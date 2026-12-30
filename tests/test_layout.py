import argparse, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import bazelify_py
import pydeps


class Layout(unittest.TestCase):
    def layout(self, files):
        d = Path(tempfile.mkdtemp())
        run = bazelify_py.Run(d / "orig", d / "work", argparse.Namespace())
        for name, text in files.items():
            p = run.copy / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        run._layout([], {})
        return run.copy

    def test_package_markers_gazelle_skips_are_given_to_tests(self):
        c = self.layout({"p/__init__.py": "", "p/a.py": "", "p/tests/__init__.py": "X = 1\n", "p/tests/test_a.py": "from . import base\n",
                         "p/tests/base.py": "", "p/q/__init__.py": "import os\n", "p/q/b.py": ""})
        data = (c / "tools/bazelify/BUILD.bazel").read_text()
        for d in ("p", "p/tests"):
            self.assertIn(f"//{d}:bazelify_data", data)
            self.assertIn('"__init__.py"', (c / d / "BUILD.bazel").read_text())
        self.assertNotIn("//p/q:bazelify_data", data)

    def test_cycle_across_directories(self):
        c = self.layout({"p/a/x.py": "import p.b.y", "p/b/y.py": "def f():\n    import p.a.x"})
        self.assertIn('"//p/a:x.py"', (c / "p/BUILD.bazel").read_text())
        self.assertIn("# gazelle:exclude x.py", (c / "p/a/BUILD.bazel").read_text())
        self.assertIn("# gazelle:resolve py p.b.y //p:p_cycle0", (c / "BUILD.bazel").read_text())

    def test_a_plugin_scanner_depends_on_every_plugin_but_not_on_empty_markers(self):
        c = self.layout({"p/plug/__init__.py": "", "p/plug/a.py": "", "p/main.py": "import pkgutil\nfrom p import plug\npkgutil.iter_modules(plug.__path__)\n"})
        build = (c / "p/BUILD.bazel").read_text()
        self.assertIn('"//p/plug:a"', build)
        self.assertNotIn("__init__\"", build)
        self.assertIn("# gazelle:resolve py p.main //p:main", (c / "BUILD.bazel").read_text())

    def test_pytest_plugins_are_found_by_entry_point(self):
        d = Path(tempfile.mkdtemp())
        for name, text in {"pytest_mpl-1.dist-info": "[pytest11]\nmpl = pytest_mpl.plugin\n", "Foo.Bar-2.0.dist-info": "[pytest11]\nx = y\n",
                           "click-8.dist-info": "[console_scripts]\na = b\n"}.items():
            (d / name).mkdir()
            (d / name / "entry_points.txt").write_text(text)
        self.assertEqual(bazelify_py.pytest_plugins(d), ["foo_bar", "pytest_mpl"])

    def test_the_project_itself_is_dropped_from_the_lock(self):
        text = "anyio==4\n    # via\n    #   httpx\n-e .\n    # via -r requirements.txt\n-e file:///x/y\nlibs/six\n    # via me\nzipp==1\n"
        self.assertEqual(pydeps.drop_local(text),
                         ("anyio==4\n    # via\n    #   httpx\nzipp==1\n", [".", "file:///x/y", "libs/six"]))

    def test_native_copy_leaves_out_everything_bazel_made(self):
        d = Path(tempfile.mkdtemp())
        (d / "repo/tools/bazelify").mkdir(parents=True)
        (d / "repo/tools/keep.py").write_text("")
        (d / "repo/bazel-notes").mkdir()
        (d / "repo/bazel-bin").symlink_to(d)
        bazelify_py.copy_without_bazel(d / "repo", d / "native")
        self.assertEqual(sorted(str(p.relative_to(d / "native")) for p in (d / "native").rglob("*")),
                         ["bazel-notes", "tools", "tools/keep.py"])

    def test_a_script_named_build_is_shadowed(self):
        c = self.layout({"scripts/build": "#!/bin/sh -e\n", "p/a.py": ""})
        self.assertTrue((c / "scripts/BUILD.bazel").exists())


if __name__ == "__main__":
    unittest.main()
