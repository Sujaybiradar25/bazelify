<div align="center">

# 🌿 bazelify 🌿

### Your repo walks in wearing `pip` and `go build`. It struts out in Bazel.

**Point your AI coding tool at a repo. Get BUILD files, receipts, and zero surprises.**

`Bzlmod` · `Gazelle` · `Python` · `Go` · `dry run first, always`

</div>

---

## 🎬 The pitch

Moving a repo to Bazel usually goes like this: you write a BUILD file, something breaks, you write another, and three weeks later you're explaining `runfiles` to a houseplant.

`bazelify` is a skill for AI coding tools that does the tedious part and **shows its work**. It converts a *copy* of your repo, runs every test both the old way and the Bazel way, and compares them one test case at a time.

You get a report. You read it. *Then* you decide whether it may touch your code.

```
  YOUR REPO              A COPY, FAR AWAY FROM YOUR REPO
 +-----------+        +--------+    +----------+    +-------+    +--------+
 | untouched |--copy->| native |--->| generate |--->| Bazel |--->| REPORT |
 |   (^_^)   |        | tests  |    |  BUILD   |    | tests |    |        |
 +-----------+        +--------+    +----------+    +-------+    +--------+
       ^                                                             |
       +----------------- only after you say "yes" ------------------+
```

## 🕺 House rules

1. **Dry run first.** Nothing lands in your repo until you've seen the findings and said yes.
2. **Convert as much as possible.** One weird file doesn't get the whole repo thrown out. It gets skipped and reported.
3. **Every failing test gets named.** With its error, likely cause and a suggested fix. No "mostly works!" hand-waving.
4. **Your code is your code.** Application source and tests are never edited, only suggestions made.
5. **Green must mean green.** Each run also plants a test that's supposed to fail, to prove Bazel notices.

## 🏆 The scoreboard

Dry runs on real open-source projects:

| Repo | Pass natively | Of those, pass under Bazel | Hand edits |
|---|---:|---:|---:|
| 🐍 flask | 494 | **494** | 0 |
| 🐍 jinja | 911 | **911** | 0 |
| 🐍 httpx | 1,417 | **1,417** | 2 |
| 🐍 pyupgrade | 1,101 | **1,101** | 0 |
| 🐍 networkx | 9,631 | **9,625** | 0 |
| 🐹 go-sqlite3 | 81 | **81** | 0 |
| 🐹 cobra | 429 | **428** | 0 |
| 🐹 gorilla/mux | 347 | **347** | 0 |
| 🐹 prometheus/client_golang | 964 | **964** | 0 |
| 🐹 gin | 802 | **798** | 0 |
| 🐹 caddy | 3,006 | **2,820** | 0 |

**What about the ones that got away?**

- **networkx (6):** skipped, because Bazel's tests couldn't find graphviz.
- **caddy (186):** 184 skipped themselves because they look for certificates using the source file's path, which Bazel shortens. One runs the `go` command, and one reads a file from another package.
- **cobra (1):** the test runs the `go` command, which Bazel tests can't see.
- **gin (4):** they expect to read their own source code while running, using its full path.
- **httpx's 2 edits:** several test files fight over port 8000, so they had to take turns.

## 🧰 What you need

| | |
|---|---|
| Always | `git`, `bazel` or `bazelisk`, Python 3.11+, network access |
| For Python repos | `uv` **or** `pip`, whichever you've got |
| For Go repos | `go` |

So far it has only been run on macOS. Linux may work, but nobody has tried it yet.

> ⚠️ A dry run executes the repo's own build and test code on your machine. Don't aim it at code you don't trust.

## 🚀 Install

You can also swap the URL below for the path to a local clone.

<details open>
<summary><b>Claude Code</b></summary>

```
/plugin marketplace add https://github.com/Sujaybiradar25/bazelify
/plugin install bazelify@bazelify
```
</details>

<details>
<summary><b>Codex</b></summary>

```bash
codex plugin marketplace add https://github.com/Sujaybiradar25/bazelify
codex plugin add bazelify@bazelify
```
</details>

<details>
<summary><b>GitHub Copilot CLI</b></summary>

```bash
copilot plugin marketplace add https://github.com/Sujaybiradar25/bazelify
copilot plugin install bazelify@bazelify
```
</details>

<details>
<summary><b>Gemini CLI</b></summary>

```bash
gemini extensions install https://github.com/Sujaybiradar25/bazelify
```
</details>

<details>
<summary><b>OpenCode, Windsurf, and anything else that reads <code>~/.agents/skills</code></b></summary>

```bash
mkdir -p ~/.agents/skills
ln -s /path/to/bazelify/skills/bazelify ~/.agents/skills/bazelify
```

Codex, Copilot CLI, Gemini CLI and Cursor read that folder too. Pick the plugin **or** the link, or you may see the skill twice.
</details>

<details>
<summary><b>Cursor</b></summary>

Open **Customize**, choose **From GitHub Repository**, enter the GitHub URL, then install `bazelify`.
</details>

<details>
<summary><b>VS Code with Copilot</b></summary>

Run **Chat: Install Plugin from Source** from the Command Palette and enter `https://github.com/Sujaybiradar25/bazelify`.
</details>

Installing is tested in Claude Code, Codex, Copilot CLI, Gemini CLI and OpenCode. The Cursor, VS Code and Windsurf steps come from their docs and haven't been tried.

## 🎤 Use it

Start a new session in your repo and say it however you like:

> *"Convert this repo to Bazel."*
>
> *"Could this project build and test under Bazel?"*
>
> *"Add Bzlmod and Gazelle here."*

Then:

1. **It dry-runs.** The first one downloads toolchains and can take several minutes. Good time for chai. ☕
2. **It investigates.** Failures are traced to a cause in the logs or code, and guesses are labelled as guesses.
3. **It reports back and stops.** Tests, failures, what wasn't converted, cycles, and decisions made for you.
4. **You say yes (or no).** On a yes, it creates a `bazelify` branch, adds the files and reruns the tests. Committing is left to you.

### uv or pip? 🥊

Both work, and there's nothing to configure: if `uv` is installed it gets the job, otherwise `pip` does.

| | `uv` | `pip` |
|---|---|---|
| Python itself | Downloads the version it needs | Needs a matching `python3.X` already installed |
| Repos with a `uv.lock` | Uses it exactly | Sticks to its versions where it can |
| Pinned packages work on | Every platform | The platform you ran it on |

So if you develop on a Mac and CI runs Linux, go with `uv`.

**What it reads:** `uv.lock`, `pyproject.toml`, `setup.py`, `setup.cfg` and your `requirements` files. On Poetry or Pipenv? Export a `requirements.txt` first.

**Got a private package index?** Its address is kept, but logins never go into the generated files. Bazel reads those from `~/.netrc`.

### Prefer driving stick?

The scripts work without an AI tool, though the "likely cause" slots in the report are then yours to fill in. Use `bazelify_py.py` for Python and `bazelify_go.py` for Go:

```bash
# Look, don't touch
python3 skills/bazelify/scripts/bazelify_py.py dryrun ~/code/my-app --work /tmp/my-app-bazel

# Read the verdict
less /tmp/my-app-bazel/REPORT.md

# Happy? Do it for real, on a new branch
python3 skills/bazelify/scripts/bazelify_py.py apply ~/code/my-app --work /tmp/my-app-bazel
```

| Option | What it does |
|---|---|
| `--work DIR` | Where the copy, logs and report go. Required, and must be outside the repo |
| `--from STAGE` | Resume at `prepare`, `baseline`, `setup`, `generate`, `test` or `report` |
| `--test-timeout MIN` | Minutes allowed for the native tests (default 30) |
| `--branch NAME` | Branch that `apply` creates |
| `--python 3.12` | Python version to use |
| `--groups test,dev` | Python dependency groups the tests need |
| `--installer pip` | Use `pip` or `uv`. By default it's `uv` if installed, else `pip` |
| `--no-extras` | Leave out optional Python dependencies |
| `--go 1.26.0` | Go version to use |

## 🔬 How small are the targets?

As small as each language allows, because small targets mean Bazel rebuilds less.

**🐍 Python: one target per file.** The catch is import cycles. Bazel doesn't allow cycles between targets, and Python repos are full of them:

```
  orders.py ---> billing.py            +-------------------+
      ^              |          ===>   | one merged target |
      |              v                 +-------------------+
      +--------- users.py
```

`bazelify` finds each loop, merges just those files into one target, and tells you how much of the repo ended up there. Flask's loop swallows 20 of its 24 source files, so editing one of them reruns every test file. Untangling a loop is the best thing you can do for your build times.

**🐹 Go: one library and one test target per package.** Go compiles whole packages, so that's as small as it gets. The compiler already bans import cycles between packages. Thanks, Go.

## 🧱 What lands in your repo

- `MODULE.bazel`, `MODULE.bazel.lock`, `.bazelrc`, `.bazelversion` and `.bazelignore`
- `BUILD.bazel` files next to your code
- For Python: a small `tools/bazelify/` folder, a pinned `requirements_bazel.txt` and `gazelle_python.yaml`
- One new line in `.gitignore`

### Keeping it fresh

| You changed | Run |
|---|---|
| Imports or files | `bazel run //:gazelle` |
| Go dependencies | `go mod tidy`, then `bazel mod tidy` |
| Python dependencies | Update `requirements_bazel.txt`, then `bazel run //:gazelle_python_manifest.update` |

## 🚧 Honest limits

- **Python and Go only.** Java and JS/TS are next on the setlist.
- **One language per repo.** If yours has both Python and Go, you pick one to convert.
- **Big cycles blunt the benefit.** See Flask, above.
- **Python test data is shared.** Changing any data file reruns every test.
- **Several Python packages in one repo?** A sub-package with its own `pyproject.toml` or `setup.py` isn't converted, so tests that import it fail under Bazel. The report says which.
- **No `--find-links` folders.** Bazel only gets Python packages from an index.
- **New Python cycles need a hand.** So do new files under a `src/` layout. Rerunning the dry run shows the lines to copy.
- **Go 1.26 or newer** is used for the build, even if your `go.mod` asks for something older. Plain `go build` also keeps some old behaviour for old `go.mod` versions, such as how `panic(nil)` works. Bazel doesn't.
- **Not covered:** C/C++ files, shell scripts, docs, linting and packaging. Keep your current commands for those.

## 🗺️ Tour of the repo

```
plugin.json                       # shared Agent Plugins manifest: Codex, Cursor, Copilot CLI, VS Code
gemini-extension.json             # Gemini CLI
.claude-plugin/                   # Claude Code manifest and marketplace; Copilot CLI reads the marketplace too
.cursor-plugin/marketplace.json   # Cursor marketplace
.agents/plugins/marketplace.json  # Codex marketplace
skills/bazelify/                  # the star of the show, shared by every tool
├── SKILL.md                      # what the AI follows
├── references/                   # per language: how targets are built, plus an error table
└── scripts/
    ├── bazelify_py.py            # Python conversion
    ├── bazelify_go.py            # Go conversion
    ├── driver.py                 # shared stages: copy, test, compare, apply
    ├── pygraph.py                # Python import graph and cycle finder
    ├── results.py, report.py     # test comparison and the report
    └── versions.json             # Bazel module versions tested together
tests/
```

## 🛠️ Hack on it

```bash
python3 -m unittest discover -s tests
```

No test dependencies to install. Write the failing test first, then the fix. If you change `versions.json`, change the versions as a set and retest: the newest releases don't always get along.

---

<div align="center">

**Built with 🌿, Gazelle, and a healthy distrust of green checkmarks.**

</div>
