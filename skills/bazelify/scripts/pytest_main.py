"""Runs pytest under Bazel, recording each test case, from a real copy of the declared files.

Bazel gives tests symlinks to the source tree. A test that writes through one
changes the real file, and a test that resolves paths ends up outside the sandbox.
"""
import os
import shutil
import sys
import tempfile

import pytest


def use_real_copy(workspace, tmp, path):
    """Copy workspace into tmp without symlinks and point path entries at the copy."""
    os.makedirs(tmp, exist_ok=True)
    new = os.path.join(os.path.realpath(tempfile.mkdtemp(dir=tmp)), "_main")
    shutil.copytree(workspace, new, ignore_dangling_symlinks=True)
    for d, _, files in os.walk(new):
        for f in files:
            p = os.path.join(d, f)
            os.chmod(p, os.stat(p).st_mode | 0o200)
    for i, p in enumerate(path):
        if p == workspace or p.startswith(workspace + os.sep):
            path[i] = new + p[len(workspace):]
    return new


if __name__ == "__main__":
    old = os.getcwd()
    new = use_real_copy(old, os.environ.get("TEST_TMPDIR") or tempfile.gettempdir(), sys.path)
    os.chdir(new)
    if os.environ.get("PYTHONPATH"):
        os.environ["PYTHONPATH"] = os.environ["PYTHONPATH"].replace(old, new)
    sys.path.insert(0, new)  # what `python -m pytest` does
    args = sys.argv[1:] + ["-p", "no:cacheprovider"]
    if os.environ.get("XML_OUTPUT_FILE"):
        args.append("--junitxml=" + os.path.join(old, os.environ["XML_OUTPUT_FILE"]))
    if os.environ.get("TESTBRIDGE_TEST_ONLY"):
        args += ["-k", os.environ["TESTBRIDGE_TEST_ONLY"]]
    code = pytest.main(args)
    # A file that collects no tests is not a failure natively either.
    sys.exit(0 if code == pytest.ExitCode.NO_TESTS_COLLECTED else code)
