"""py_test replacement that really runs pytest. A plain py_test on a pytest file passes without running any test."""

load("@rules_python//python:defs.bzl", "py_test")
load(":plugins.bzl", "PYTEST_PLUGINS")

def pytest_test(name, srcs, deps = [], args = [], data = [], **kwargs):
    main = Label("//tools/bazelify:pytest_main.py")
    extra = [Label("@pip//pytest"), Label("//tools/bazelify:dist_info")] + [Label(p) for p in PYTEST_PLUGINS]
    have = [native.package_relative_label(d) for d in deps]
    py_test(
        name = name,
        srcs = srcs + [main],
        main = main,
        args = ["$(rootpath %s)" % s for s in srcs] + args,
        data = data + [Label("//tools/bazelify:data")],
        deps = deps + [d for d in extra if d not in have],
        **kwargs
    )
