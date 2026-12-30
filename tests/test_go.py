import argparse, json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import bazelify_go
import driver
import results


def ev(**k):
    return json.dumps(k)


class GoResults(unittest.TestCase):
    def test_go_json(self):
        text = "\n".join([
            "go: downloading x v1", ev(Action="run", Package="m/a", Test="TestX"),
            ev(Action="output", Package="m/a", Test="TestX/s", Output="=== RUN   TestX/s\n"),
            ev(Action="output", Package="m/a", Test="TestX/s", Output="    a_test.go:9: want 1\n"),
            ev(Action="fail", Package="m/a", Test="TestX/s"), ev(Action="fail", Package="m/a", Test="TestX"),
            ev(Action="pass", Package="m/a", Test="TestOK"), ev(Action="skip", Package="m/a", Test="TestS"),
            ev(Action="fail", Package="m/a"),
            ev(Action="skip", Package="m/none"),
            ev(ImportPath="m/b [m/b.test]", Action="build-output", Output="b.go:1: undefined: q\n"),
            ev(ImportPath="m/b [m/b.test]", Action="build-fail"),
            ev(Action="fail", Package="m/b", FailedBuild="m/b [m/b.test]")])
        got = results.parse_go_json(text)
        self.assertEqual({k: v[0] for k, v in got.items()}, {
            "m/a::TestX/s": "failed", "m/a::TestX": "failed", "m/a::TestOK": "passed", "m/a::TestS": "skipped",
            "m/b::(did not build)": "failed"})
        self.assertEqual(got["m/a::TestX/s"][1], "a_test.go:9: want 1")
        self.assertIn("undefined: q", got["m/b::(did not build)"][1])

    def test_a_package_that_dies_without_a_failing_test_is_kept(self):
        got = results.parse_go_json("\n".join([
            ev(Action="pass", Package="m/a", Test="TestOK"),
            ev(Action="output", Package="m/a", Output="panic: boom\n"), ev(Action="fail", Package="m/a")]))
        self.assertEqual(got["m/a::(package failed)"], ("failed", "panic: boom"))


    def test_detail_prefers_the_assertion_over_logs(self):
        self.assertEqual(results.go_detail('{"level":"info"}\n    x_test.go:4: want 1\nmore').splitlines()[0], "x_test.go:4: want 1")

    def test_parent_of_a_failed_subtest_says_so(self):
        got = results.parse_go_json("\n".join([ev(Action="fail", Package="m", Test="T/s"), ev(Action="fail", Package="m", Test="T")]))
        self.assertEqual(got["m::T"][1], "a subtest failed")

    def test_random_temp_paths_in_names_are_normalised(self):
        a = results.go_name("TestX//var/folders/1m/abc/T/TestX241/001")
        b = results.go_name("TestX//Users/me/sandbox/_tmp/77/TestX9/001")
        self.assertEqual((a, a), (b, "TestX/<temp path>"))

    def test_memory_addresses_in_names_are_normalised_and_a_failure_is_kept(self):
        self.assertEqual(results.go_name("T/A{(*A)(0x1a75a598080)}_0x1F"), "T/A{(*A)(<address>)}_0x1F")
        text = "\n".join([ev(Action="fail", Package="m", Test="T/0x1a75a598080"), ev(Action="pass", Package="m", Test="T/0x1a75a5980c0")])
        self.assertEqual(results.parse_go_json(text)["m::T/<address>"][0], "failed")


class TestData(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        for f in ("a/a_test.go", "a/cases/1.txt", "a/testdata/x", "a/local.pem", "certs/leaf.pem", "certs/c.go", "a/sub/s.go", "README.md"):
            (self.d / f).parent.mkdir(parents=True, exist_ok=True)
            (self.d / f).write_text("")

    def refs(self, text):
        (self.d / "a/a_test.go").write_text(text)
        return bazelify_go.data_paths(self.d, "a/a_test.go")

    def test_paths_in_strings(self):
        self.assertEqual(self.refs('x("./cases"); y("../certs/leaf.pem"); z(`cert ../certs`); w("local.pem")'),
                         {"a/cases", "certs/leaf.pem", "certs", "a/local.pem"})

    def test_things_that_are_not_data(self):
        self.assertEqual(self.refs('"testdata/x" "sub" "../../etc" ".." "../" "nope.txt" "LOCAL.pem" "a_test.go" "m/a"'), set())

    def test_go_files_opened_as_data(self):
        (self.d / "a/form.go").write_text("package a")
        self.assertEqual(self.refs('os.Open("form.go"); os.Open("../certs/c.go"); os.Open("a_test.go")'), {"a/form.go", "certs/c.go"})
        (self.d / "BUILD.bazel").write_text("")
        (self.d / "certs/BUILD.bazel").write_text("")
        (self.d / "a/BUILD.bazel").write_text('go_test(\n    name = "a_test",\n    srcs = ["a_test.go"],\n)\n')
        bazelify_go.declare_data(self.d, ["a/a_test.go"])
        self.assertIn('"form.go"', (self.d / "a/BUILD.bazel").read_text())
        self.assertIn('srcs = ["c.go"],', (self.d / "certs/BUILD.bazel").read_text())

    def test_running_it_again_changes_nothing(self):
        (self.d / "BUILD.bazel").write_text("")
        (self.d / "certs/BUILD.bazel").write_text('go_library(name = "certs")\n')
        (self.d / "a/BUILD.bazel").write_text('go_test(\n    name = "a_test",\n    srcs = ["a_test.go"],\n)\n')
        (self.d / "a/a_test.go").write_text('"./cases" "../certs/leaf.pem"')
        builds = [self.d / "a/BUILD.bazel", self.d / "certs/BUILD.bazel"]
        bazelify_go.declare_data(self.d, ["a/a_test.go"])
        once = [b.read_text() for b in builds]
        bazelify_go.declare_data(self.d, ["a/a_test.go"])
        self.assertEqual([b.read_text() for b in builds], once)

    def test_testdata_that_gazelle_leaves_out(self):
        """Gazelle doesn't attach testdata/ once a Go package inside it has a BUILD file."""
        for f, text in {"BUILD.bazel": "", "a/a_test.go": "", "a/testdata/t.tmpl": "", "a/testdata/pb/x.go": "", "a/testdata/pb/BUILD.bazel": "",
                        "a/BUILD.bazel": 'go_test(\n    name = "a_test",\n    srcs = ["a_test.go"],\n)\n'}.items():
            (self.d / f).parent.mkdir(parents=True, exist_ok=True)
            (self.d / f).write_text(text)
        self.assertEqual(bazelify_go.declare_data(self.d, ["a/a_test.go"]), {})  # expected, so not worth reporting
        self.assertIn('data = glob(["testdata/**"], allow_empty = True),  # keep', (self.d / "a/BUILD.bazel").read_text())
        (self.d / "a/testdata/BUILD.bazel").write_text("")
        (self.d / "a/BUILD.bazel").write_text('go_test(\n    name = "a_test",\n    srcs = ["a_test.go"],\n)\n')
        bazelify_go.declare_data(self.d, ["a/a_test.go"])
        self.assertIn('data = ["//a/testdata:bazelify_data"],  # keep', (self.d / "a/BUILD.bazel").read_text())

    def test_data_is_declared_on_the_test_and_in_the_owning_package(self):
        (self.d / "BUILD.bazel").write_text("")
        (self.d / "certs/BUILD.bazel").write_text("go_library(name = \"certs\")\n")
        (self.d / "a/BUILD.bazel").write_text('go_test(\n    name = "a_test",\n    srcs = ["a_test.go"],\n    data = glob(["testdata/**"]),\n)\n')
        (self.d / "a/a_test.go").write_text('"./cases" "../certs/leaf.pem"')
        bazelify_go.declare_data(self.d, ["a/a_test.go"])
        a, c = (self.d / "a/BUILD.bazel").read_text(), (self.d / "certs/BUILD.bazel").read_text()
        self.assertIn('data = glob(["cases/**", "testdata/**"], allow_empty = True) + ["//certs:bazelify_data"],  # keep', a)
        self.assertIn('"leaf.pem"', c)


class GoLayout(unittest.TestCase):
    def test_sdk_version(self):
        f = bazelify_go.sdk_version
        self.assertEqual(f("module m\n\ngo 1.19\n", "1.26.0"), "1.26.0")
        self.assertEqual(f("module m\ngo 1.27\n", "1.26.0"), "1.27.0")
        self.assertEqual(f("module m\ngo 1.26\ntoolchain go1.27.2\n", "1.26.0"), "1.27.2")

    def test_scan(self):
        d = Path(tempfile.mkdtemp())
        for f in ("go.mod", "a.go", "sub/b.go", "sub/testdata/x.go", "_ex/c.go", "vendor/v/v.go", "tools/go.mod", "tools/t.go"):
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text("package x")
        files, extra, nested, total = bazelify_go.scan(d)
        self.assertEqual((files, extra, nested, total), (["a.go", "sub/b.go"], {"_ex": ["_ex/c.go"]}, ["tools"], 5))

    def test_folders_go_ignores_are_kept_only_if_they_build(self):
        d = Path(tempfile.mkdtemp())
        run = bazelify_go.Run(d / "orig", d / "work", argparse.Namespace(go=None))
        for f, text in {"go.mod": "module m\ngo 1.26\n", "a.go": "", "_ok/a.go": "", "_bad/b.go": ""}.items():
            (run.copy / f).parent.mkdir(parents=True, exist_ok=True)
            (run.copy / f).write_text(text)
        run.detect()
        run.save(tagged_out=[], native={}, broken_extra={"_bad": "undefined: x"})
        run.setup()
        self.assertEqual(run.state["files"], ["_ok/a.go", "a.go"])
        self.assertIn("# gazelle:exclude _bad", (run.copy / "BUILD.bazel").read_text())
        self.assertIn("undefined: x", run.state["not_converted"]["_bad/"])


class Secrets(unittest.TestCase):
    def test_credentials_in_urls_are_removed(self):
        self.assertEqual(driver.redact("GET https://user%3D:p+w@host.com/x and https://ok.com/a@b"),
                         "GET https://***@host.com/x and https://ok.com/a@b")


if __name__ == "__main__":
    unittest.main()
