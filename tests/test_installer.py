import argparse, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import bazelify_py
import driver
import pydeps
from driver import Stop


def item(name, version, url="https://x/y.whl", direct=False, **info):
    return {"metadata": {"name": name, "version": version}, "is_direct": direct, "download_info": {"url": url, **info}}


class PipPins(unittest.TestCase):
    def test_index_packages_are_pinned_without_their_url(self):
        report = {"install": [item("Zed", "2"), item("abc", "1.0", url="https://user:pw@host/abc.whl", archive_info={})]}
        self.assertEqual(pydeps.pip_pins(report), (["abc==1.0", "Zed==2"], []))

    def test_subdirectories_are_kept(self):
        one = item("g", "1", url="https://h/g.git", direct=True, vcs_info={"vcs": "git", "commit_id": "abc"})
        one["download_info"]["subdirectory"] = "py"
        self.assertEqual(pydeps.pip_pins({"install": [one]})[0], ["g @ git+https://h/g.git@abc#subdirectory=py"])

    def test_local_projects_are_dropped(self):
        report = {"install": [item("me", "1", url="file:///w/native", direct=True, dir_info={"editable": True})]}
        report["install"].append(item("w", "1", url="file:///w/native/wheels/w%2B1.whl", direct=True, archive_info={}))
        self.assertEqual(pydeps.pip_pins(report), ([], ["/w/native", "/w/native/wheels/w+1.whl"]))

    def test_git_and_url_dependencies_keep_their_source(self):
        report = {"install": [item("g", "1", url="https://h/g.git", direct=True, vcs_info={"vcs": "git", "commit_id": "abc"}),
                              item("u", "1", url="https://h/u.whl", direct=True, archive_info={})]}
        self.assertEqual(pydeps.pip_pins(report)[0], ["g @ git+https://h/g.git@abc", "u @ https://h/u.whl"])


class Requirements(unittest.TestCase):
    def tidy(self, files, start=("requirements.txt",)):
        d = Path(tempfile.mkdtemp())
        for f, text in files.items():
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text(text)
        return d, pydeps.tidy_requirements(d, start)

    def test_self_installs_are_removed_and_their_extras_kept(self):
        for line in (".", "./", "-e .", "-e.", "--editable=.", "file:.", "-e file:.", "acme @ file:."):
            d, got = self.tidy({"requirements.txt": f"x\n{line}\n"})
            self.assertEqual((got.itself, got.extras), (True, set()), line)
            self.assertEqual((d / "requirements.txt").read_text().split(), ["x"], line)
        for line in (".[a,b]", "-e .[a, b]  # note", "-e '.[a,b]'", "acme[a,b] @ file:."):
            self.assertEqual(self.tidy({"requirements.txt": line})[1].extras, {"a", "b"}, line)

    def test_self_install_with_pip_options(self):
        d, got = self.tidy({"requirements.txt": "-e .[a] --config-settings editable_mode=compat\nx\n"})
        self.assertEqual((got.itself, got.extras), (True, {"a"}))
        self.assertEqual((d / "requirements.txt").read_text().split(), ["x"])

    def test_url_logins_that_pip_drops_are_put_back(self):
        _, got = self.tidy({"requirements.txt": "p @ https://u:pw@h/p.whl\nq @ git+https://tok@h/q.git@main#subdirectory=s\n-i https://a:b@h/simple\n"})
        pins = "p @ https://h/p.whl\nq @ git+https://h/q.git@abc#subdirectory=s\nz==1\n"
        self.assertEqual(pydeps.restore_logins(pins, got.logins),
                         "p @ https://u:pw@h/p.whl\nq @ git+https://tok@h/q.git@abc#subdirectory=s\nz==1\n")

    def test_other_lines_stay(self):
        for line in ("-e ./plugins/x", "./libs/foo", "# -e .", "git+https://h/x", "six==1.0 ; python_version < '4'"):
            d, got = self.tidy({"requirements.txt": line + "\n"})
            self.assertFalse(got.itself, line)
            self.assertEqual((d / "requirements.txt").read_text().strip(), line)

    def test_nested_files_are_followed_once(self):
        _, got = self.tidy({"requirements.txt": "-r req/a.in\n", "req/a.in": "-r ../requirements.txt\n-r b.in\n", "req/b.in": "-e ."})
        self.assertTrue(got.itself)

    def test_hashes_are_removed_over_continued_lines(self):
        d, _ = self.tidy({"requirements.txt": "idna==3.6 \\\n    --hash=sha256:aa \\\n    --hash=sha256:bb\n    # via x\nsix==1\n"})
        self.assertEqual([l.strip() for l in (d / "requirements.txt").read_text().splitlines()], ["idna==3.6", "# via x", "six==1"])

    def test_editable_git_becomes_a_normal_dependency(self):
        d, _ = self.tidy({"requirements.txt": "-e git+https://h/x@1#egg=x\n"})
        self.assertEqual((d / "requirements.txt").read_text().strip(), "git+https://h/x@1#egg=x")

    def test_index_options_are_collected_with_paths_from_the_root(self):
        _, got = self.tidy({"requirements.txt": "-r req/a.txt\n--extra-index-url https://u:p@h/s\n", "req/a.txt": "-f ./wheels\n-i https://h/simple\n", "req/wheels/x": ""})
        self.assertEqual(sorted(got.index), ["--extra-index-url https://u:p@h/s", "--find-links ./req/wheels", "--index-url https://h/simple"])


class Logins(unittest.TestCase):
    def test_logins_are_removed_but_variables_and_ssh_users_stay(self):
        for a, b in (("https://u:p@h/x", "https://h/x"), ("https://token@h/x", "https://h/x"), ("https://${U}:${P}@h/x", "https://${U}:${P}@h/x"),
                     ("git+ssh://git@h/x@abc", "git+ssh://git@h/x@abc"), ("git+https://h/x.git@abc", "git+https://h/x.git@abc")):
            self.assertEqual(pydeps.strip_logins(a), b)

    def test_redact_handles_awkward_passwords_and_tokens(self):
        self.assertNotIn("se", driver.redact("at https://bob:s/e@se@host/x ok"))
        self.assertNotIn("SECRET", driver.redact("https://h/x?a=1&token=SECRET"))
        self.assertEqual(driver.redact("http://h:80/a@b"), "http://h:80/a@b")

    def test_a_timed_out_log_is_redacted_and_input_is_closed(self):
        d = Path(tempfile.mkdtemp())
        run = driver.Driver(d / "r", d / "w", argparse.Namespace())
        with self.assertRaises(Stop):
            run.sh("slow", "sh", "-c", "echo https://bob:hunter2@h/x; sleep 5", cwd=d, timeout=0.5)
        self.assertNotIn("hunter2", (d / "w/logs/slow.log").read_text())
        self.assertEqual(run.sh("stdin", "sh", "-c", "read x || echo closed", cwd=d)[1].strip(), "closed")


class Sources(unittest.TestCase):
    PP = {"project": {"dependencies": ["Six>=1", "idna"]}, "dependency-groups": {"dev": [{"include-group": "t"}], "t": ["gitdep"], "docs": ["wsdep"]}}

    def test_pip_gets_the_source_uv_would_use(self):
        pp = {**self.PP, "tool": {"uv": {"sources": {"six": {"path": "libs/six"}, "gitdep": {"git": "https://h/g", "rev": "abc", "subdirectory": "py"}, "wsdep": {"workspace": True}}}}}
        self.assertEqual(pydeps.uv_sources(pp, [], ["dev"]), ["./libs/six", "gitdep @ git+https://h/g@abc#subdirectory=py"])

    def test_a_source_pip_cannot_follow_stops(self):
        for source in ({"workspace": True}, {"index": "corp"}, [{"path": "a", "marker": "x"}]):
            with self.assertRaisesRegex(Stop, "idna.*uv"):
                pydeps.uv_sources({**self.PP, "tool": {"uv": {"sources": {"idna": source}}}}, [], [])


class PythonSpec(unittest.TestCase):
    def test_specifiers(self):
        for spec, ok in {"==3.13.*": [13], "~=3.13": [13, 14], "~=3.12.1": [12], ">=3.9,<=3.12": [9, 10, 11], ">=3.10,<3.12": [10, 11], ">3.12": [12, 13, 14],
                         "!=3.12.*,>=3.11": [11, 13, 14], ">=3.13.2": [13, 14], ">=2.7, !=3.0.*": [9, 10, 11, 12, 13, 14], "<4": [9, 10, 11, 12, 13, 14], "": [9, 10, 11, 12, 13, 14]}.items():
            self.assertEqual([m for m in range(9, 15) if pydeps.allows(spec, m)], ok, spec)

    def test_setup_files_are_read(self):
        for f, text in {"setup.py": "setup(python_requires='>=3.13')", "setup.cfg": "[options]\npython_requires = >=3.13\n"}.items():
            d = Path(tempfile.mkdtemp())
            (d / f).write_text(text)
            self.assertEqual(pydeps.python_spec(d, {}), ">=3.13", f)


class Projects(unittest.TestCase):
    def test_which_extras_and_files_are_skipped(self):
        for name in ("docs", "doc", "requirements-docs.txt", "dev_docs", "lint", "documentation"):
            self.assertTrue(pydeps.SKIP.search(name), name)
        for name in ("docker", "requirements-docker.txt", "test"):
            self.assertFalse(pydeps.SKIP.search(name), name)

    def test_the_file_that_describes_the_project(self):
        d = Path(tempfile.mkdtemp())
        self.assertIsNone(pydeps.project_file(d, {"tool": {}}))
        (d / "setup.cfg").write_text("[flake8]\n")
        self.assertIsNone(pydeps.project_file(d, {"build-system": {}}))
        (d / "setup.cfg").write_text("[metadata]\nname = x\n")
        self.assertEqual(pydeps.project_file(d, {"build-system": {}}), "setup.cfg")
        (d / "setup.py").write_text("")
        self.assertEqual(pydeps.project_file(d, {}), "setup.py")
        self.assertEqual(pydeps.project_file(d, {"project": {}}), "pyproject.toml")


class UvLock(unittest.TestCase):
    def test_versions_become_constraints(self):
        lock = '''[[package]]
name = "me"
version = "1"
source = { editable = "." }
[[package]]
name = "a"
version = "2"
source = { registry = "https://pypi.org/simple" }
[[package]]
name = "forked"
version = "1"
source = { registry = "https://pypi.org/simple" }
[[package]]
name = "forked"
version = "2"
source = { registry = "https://pypi.org/simple" }
'''
        self.assertEqual(pydeps.uv_lock_constraints(lock), ["a==2"])

    def test_forked_versions_keep_their_markers(self):
        lock = "".join(f"""[[package]]
name = "idna"
version = "{v}"
source = {{ registry = "x" }}
resolution-markers = ["{m}", "sys_platform == 'x'"]
""" for v, m in (("3.4", "python_full_version < '3.11'"), ("3.6", "python_full_version >= '3.11'")))
        self.assertEqual(pydeps.uv_lock_constraints(lock), ["idna==3.4 ; (python_full_version < '3.11') or (sys_platform == 'x')",
                                                            "idna==3.6 ; (python_full_version >= '3.11') or (sys_platform == 'x')"])


class Choice(unittest.TestCase):
    def run_with(self, have, requires=">=3.10", **opts):
        d = Path(tempfile.mkdtemp())
        run = bazelify_py.Run(d / "orig", d / "work", argparse.Namespace(**{"python": None, "installer": None, **opts}))
        run.copy.mkdir(parents=True)
        (run.copy / "pyproject.toml").write_text(f'[project]\nname = "x"\nrequires-python = "{requires}"\n')
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(bazelify_py.shutil, "which", lambda c: f"/bin/{c}" if c in have else None).start()
        return run

    def test_uv_is_preferred_and_pip_is_the_fallback(self):
        self.assertEqual(self.run_with(["uv"]).installer, "uv")
        self.assertEqual(self.run_with([]).installer, "pip")
        self.assertEqual(self.run_with(["uv"], installer="pip").installer, "pip")

    def test_pip_uses_an_installed_python_the_project_allows(self):
        self.assertEqual(self.run_with(["python3.12", "python3.13"])._python(), "3.12")
        self.assertEqual(self.run_with(["python3.9", "python3.11", "python3.13"])._python(), "3.13")
        self.assertEqual(self.run_with(["python3.10", "python3.14"], requires=">=3.10,<3.12")._python(), "3.10")

    def test_uv_requested_but_missing(self):
        with self.assertRaisesRegex(Stop, "uv isn't installed"):
            self.run_with([], installer="uv").installer

    def test_uv_also_respects_the_python_rule(self):
        self.assertEqual(self.run_with(["uv"], requires="==3.13.*")._python(), "3.13")

    def test_no_suitable_python_says_what_to_do(self):
        with self.assertRaisesRegex(Stop, "uv"):
            self.run_with(["python3.9"])._python()


if __name__ == "__main__":
    unittest.main()
