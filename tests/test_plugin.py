import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "bazelify"


def load(path):
    return json.loads((ROOT / path).read_text())


class Packaging(unittest.TestCase):
    def test_every_manifest_agrees_on_name_version_and_description(self):
        want = load("plugin.json")
        for f in (".claude-plugin/plugin.json", "gemini-extension.json"):
            got = load(f)
            for key in ("name", "version", "description"):
                self.assertEqual(got[key], want[key], f"{key} in {f}")

    def test_every_marketplace_lists_this_repo_as_the_plugin(self):
        for f in (".claude-plugin/marketplace.json", ".cursor-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
            (entry,) = load(f)["plugins"]
            self.assertEqual(entry["name"], load("plugin.json")["name"], f)
            source = entry["source"]
            self.assertEqual(source if isinstance(source, str) else source["path"], "./", f)

    def test_portable_manifest_has_only_fields_in_the_standard(self):
        allowed = {"$schema", "name", "version", "description", "author", "homepage", "repository", "license", "keywords", "extensions"}
        self.assertLessEqual(set(load("plugin.json")), allowed)

    def test_skill_frontmatter_follows_the_agent_skills_spec(self):
        head = (SKILL / "SKILL.md").read_text().split("---")[1]
        fields = dict(line.split(": ", 1) for line in head.strip().splitlines())
        self.assertEqual(fields["name"], SKILL.name)
        self.assertLessEqual(len(fields["description"]), 1024)
        self.assertLessEqual(len(fields["compatibility"]), 500)
        for value in fields.values():
            self.assertNotIn(": ", value)  # would need quoting in YAML

    def test_files_named_in_the_skill_exist(self):
        text = (SKILL / "SKILL.md").read_text()
        for f in set(re.findall(r"`(references/\w+\.md)`", text)):
            self.assertTrue((SKILL / f).is_file(), f)
        for f in set(re.findall(r"`(\w+\.py)`", text)):
            self.assertTrue((SKILL / "scripts" / f).is_file(), f)


if __name__ == "__main__":
    unittest.main()
