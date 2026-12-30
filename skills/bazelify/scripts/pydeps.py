"""Read a Python project's dependency files. Used by bazelify_py.py."""
import configparser
import os
import re
import tomllib
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

from driver import Stop

# Documentation and lint dependencies add many packages that no test needs.
SKIP = re.compile(r"(^|[-_./])docs?([-_./]|$)|documentation|lint|release|typing|mypy|develop|example")
SELF = re.compile(r"""(?:(?:-e|--editable)[\s=]*)?["']?(?:[\w.-]+\s*(?:\[([^]]*)\])?\s*@\s*)?(?:file:)?\./?(?:\[([^]]*)\])?["']?""")
LOGIN = re.compile(r"(https?://)[^/\s]+@([^\s#;@]+)")
INDEX = re.compile(r"(--index-url|-i|--extra-index-url|--find-links|-f)[\s=]+(\S+)")
LONG = {"-i": "--index-url", "-f": "--find-links"}


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _name(requirement):
    return norm(re.match(r"\s*([\w.-]*)", requirement)[1])


# -- which Python ---------------------------------------------------------
def python_spec(root, pyproject):
    """The project's Python version rule, or an empty string."""
    spec = pyproject.get("project", {}).get("requires-python")
    if spec:
        return spec
    cfg = _setup_cfg(root)
    if cfg.has_option("options", "python_requires"):
        return cfg.get("options", "python_requires").strip()
    setup = Path(root) / "setup.py"
    m = re.search(r"""python_requires\s*=\s*["']([^"']+)["']""", setup.read_text(errors="replace")) if setup.exists() else None
    return m[1] if m else ""


def allows(spec, minor):
    """Does the rule allow the newest patch release of Python 3.minor?"""
    have = (3, minor, 99)
    for op, version, star in re.findall(r"(===|==|~=|!=|<=|>=|<|>)\s*([\d.]+?)(\.\*)?(?=\s|,|$)", spec):
        want = tuple(int(x) for x in version.split("."))
        same = have[:len(want)] == want
        full = want + (0,) * (3 - len(want))
        ok = {"==": same, "===": same, "!=": not (same and (star or len(want) == 3)), "<=": have <= full, ">=": have >= full,
              "<": have < full, ">": have > full, "~=": have >= full and have[:len(want) - 1] == want[:-1]}[op]
        if not ok:
            return False
    return True


# -- what the project declares --------------------------------------------
def _setup_cfg(root):
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cfg.read(Path(root) / "setup.cfg", encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError):
        pass
    return cfg


def project_file(root, pyproject):
    """The file that lists the project's own dependencies, or None."""
    if "project" in pyproject:
        return "pyproject.toml"
    if (Path(root) / "setup.py").exists():
        return "setup.py"
    cfg = _setup_cfg(root)
    if cfg.has_option("metadata", "name") or cfg.has_section("options"):
        return "setup.cfg"
    return None


def group_requirements(pyproject, groups):
    """Requirement strings in these dependency groups, including nested groups."""
    out, seen, todo = [], set(), list(groups)
    while todo:
        g = todo.pop()
        if g in seen:
            continue
        seen.add(g)
        for r in pyproject.get("dependency-groups", {}).get(g, []):
            if isinstance(r, str):
                out.append(r)
            elif "include-group" in r:
                todo.append(r["include-group"])
    return out


def uv_sources(pyproject, extras, groups):
    """pip arguments for dependencies that [tool.uv.sources] takes from somewhere other than the index.

    pip ignores that table, so it would install whatever has the same name on the public index.
    """
    sources = {norm(k): v for k, v in pyproject.get("tool", {}).get("uv", {}).get("sources", {}).items()}
    project = pyproject.get("project", {})
    wanted = project.get("dependencies", []) + group_requirements(pyproject, groups)
    for e in extras:
        wanted += project.get("optional-dependencies", {}).get(e, [])
    out = []
    for name in dict.fromkeys(map(_name, wanted)):
        s = sources.get(name)
        if s is None or name == norm(project.get("name", "")):
            continue
        sub = f"#subdirectory={s['subdirectory']}" if isinstance(s, dict) and "subdirectory" in s else ""
        if isinstance(s, dict) and "path" in s:
            out.append(s["path"] if os.path.isabs(s["path"]) else "./" + os.path.normpath(s["path"]))
        elif isinstance(s, dict) and "git" in s:
            ref = s.get("rev") or s.get("tag") or s.get("branch")
            out.append(f"{name} @ git+{s['git']}" + (f"@{ref}" if ref else "") + sub)
        elif isinstance(s, dict) and "url" in s:
            out.append(f"{name} @ {s['url']}{sub}")
        else:
            raise Stop(f"pip can't follow the [tool.uv.sources] entry for {name}, and could install an unrelated public package instead. "
                       "Install uv and rerun with --installer uv.")
    return out


def tidy_requirements(root, files):
    """Rewrite requirements files so they can be resolved together with the project. Only for a throwaway copy.

    Returns itself (did a file install the project?), extras (that it asked for), index (its index options)
    and logins ({dependency URL without its login: the same with it}).
    """
    root = Path(root).resolve()
    found = SimpleNamespace(itself=False, extras=set(), index=[], logins={})
    todo, seen = [root / f for f in files], set()
    while todo:
        f = todo.pop().resolve()
        if f in seen or not f.is_file():
            continue
        seen.add(f)
        raw = f.read_bytes()
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
        out = []
        for line in re.sub(r"\\\r?\n", " ", text).splitlines():
            # One hash makes pip demand hashes for everything, including the project itself.
            line = re.sub(r"\s+--hash[=\s]\s*\S+", "", line)
            bare = re.sub(r"(^|\s+)#.*", "", line).strip()
            m = SELF.fullmatch(re.sub(r"\s+--(?:config-settings?|global-option|install-option)[=\s].*", "", bare))
            if m:
                found.itself = True
                found.extras |= {e.strip() for e in (m[1] or m[2] or "").split(",") if e.strip()}
                continue
            m = INDEX.fullmatch(bare)
            if m:
                value = m[2]
                if m[1] in ("-f", "--find-links") and "://" not in value and (f.parent / value).exists():
                    value = "./" + os.path.relpath((f.parent / value).resolve(), root)
                found.index.append(f"{LONG.get(m[1], m[1])} {value}")
            else:
                found.logins.update((u[1] + u[2], u[0]) for u in LOGIN.finditer(bare))
            m = re.match(r"(?:-r|--requirement|-c|--constraint)[\s=]*(\S+)", bare)
            if m:
                todo.append(f.parent / m[1])
            out.append(re.sub(r"^\s*(?:-e|--editable)[\s=]*(?=(?:git|hg|svn|bzr)\+)", "", line))
        f.write_text("\n".join(out) + "\n")
    found.index = list(dict.fromkeys(found.index))
    return found


# -- what an installer resolved -------------------------------------------
def strip_logins(text):
    """Remove logins from http(s) URLs. ${VARIABLES} are not secrets, and stay."""
    return re.sub(r"(https?://)(?![^/\s]*\$\{)[^/@\s]+@", r"\1", text)


def restore_logins(pins, logins):
    """Put back the logins that pip leaves out of its report, for the native install only."""
    for url, full in logins.items():
        pins = re.sub(re.escape(url) + r"(?=[@#\s]|$)", lambda _: full, pins)
    return pins


def drop_local(lock):
    """Remove local projects and files, which only exist in this repo. Returns the rest and their paths."""
    kept, dropped, skipping = [], [], False
    for line in lock.splitlines(keepends=True):
        if not line.startswith((" ", "#")):
            m = re.match(r"(?:-e\s+|[\w.-]+(?:\[[^]]*\])?\s*@\s*(?=file:))?(file:\S+|\.{0,2}/\S*|\.(?=\s|$)|[\w.-]+/\S*)", line)
            skipping = bool(m)
            if m:
                dropped.append(m[1])
        if not skipping:
            kept.append(line)
    return "".join(kept), dropped


def pip_pins(report):
    """(pinned requirements, paths of local projects and files) from a `pip install --report` file."""
    pins, local = [], []
    for item in report["install"]:
        name, info = item["metadata"]["name"], item["download_info"]
        sub = f"#subdirectory={info['subdirectory']}" if info.get("subdirectory") else ""
        if item.get("is_direct") and info["url"].startswith("file:") and "vcs_info" not in info:
            local.append(unquote(urlsplit(info["url"]).path))
        elif item.get("is_direct") and "vcs_info" in info:
            pins.append(f"{name} @ {info['vcs_info']['vcs']}+{info['url']}@{info['vcs_info']['commit_id']}{sub}")
        elif item.get("is_direct"):
            pins.append(f"{name} @ {info['url']}{sub}")
        else:
            pins.append(f"{name}=={item['metadata']['version']}")
    return sorted(pins, key=str.lower), local


def uv_lock_constraints(text):
    """Versions in uv.lock, for pip. A package locked at several versions keeps the marker of each."""
    versions = defaultdict(dict)
    for p in tomllib.loads(text).get("package", []):
        if "registry" in p.get("source", {}) and "version" in p:
            versions[p["name"]][p["version"]] = p.get("resolution-markers", [])
    out = []
    for name, found in sorted(versions.items()):
        for version, markers in found.items():
            if len(found) == 1:
                out.append(f"{name}=={version}")
            elif markers:
                out.append(f"{name}=={version} ; " + " or ".join(f"({m})" for m in markers))
    return out
