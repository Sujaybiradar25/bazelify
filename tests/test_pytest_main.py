import os, subprocess, sys, tempfile, types, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
sys.modules.setdefault("pytest", types.ModuleType("pytest"))
import pytest_main


class RealCopy(unittest.TestCase):
    def test_writes_cannot_reach_the_source_tree(self):
        base = Path(tempfile.mkdtemp())
        (base / "src_tree/pkg").mkdir(parents=True)
        source = base / "src_tree/pkg/data.txt"
        source.write_text("original")
        run = base / "runfiles/_main"
        (run / "pkg").mkdir(parents=True)
        (run / "pkg/data.txt").symlink_to(source)
        path = [str(run), str(run / "pkg"), "/elsewhere"]
        new = pytest_main.use_real_copy(str(run), str(base / "tmp"), path)
        copied = Path(new) / "pkg/data.txt"
        self.assertFalse(copied.is_symlink())
        copied.write_text("changed")
        self.assertEqual(source.read_text(), "original")
        self.assertEqual(path, [new, os.path.join(new, "pkg"), "/elsewhere"])


if __name__ == "__main__":
    unittest.main()
