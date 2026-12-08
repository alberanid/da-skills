"""Every skill follows the Agent Skills specification (agentskills.io), the
format Claude Code, Codex, OpenCode, pi and omp read: so a skill directory
works when linked into any of their skills roots, not only through the
Claude Code plugin."""
import re
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / 'skills'
# The spec's frontmatter fields; harnesses reject or ignore others.
FIELDS = {'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'}
LINK = re.compile(r'\]\(([^)#\s]+)(?:#[^)]*)?\)')


def frontmatter(text):
    """The top-level `key: value` pairs between the leading --- lines."""
    if not text.startswith('---\n'):
        return None
    block = text[4:text.index('\n---\n', 4)]
    return dict(line.split(': ', 1) for line in block.splitlines()
                if line and not line.startswith((' ', '\t')))


class SkillSpecTest(unittest.TestCase):
    def skills(self):
        found = sorted(p for p in SKILLS.iterdir() if (p / 'SKILL.md').is_file())
        self.assertTrue(found)
        return found

    def test_frontmatter(self):
        for skill in self.skills():
            with self.subTest(skill.name):
                meta = frontmatter((skill / 'SKILL.md').read_text())
                if meta is None:
                    self.fail('SKILL.md must start with --- frontmatter')
                self.assertLessEqual(set(meta), FIELDS)
                self.assertRegex(meta['name'], r'^[a-z0-9]+(-[a-z0-9]+)*$')
                self.assertLessEqual(len(meta['name']), 64)
                self.assertEqual(meta['name'], skill.name, 'name must match the directory')
                self.assertTrue(0 < len(meta['description']) <= 1024)

    def test_relative_links_stay_inside_the_skill(self):
        # Harnesses resolve references against the skill directory; a link out
        # of it breaks once the directory is linked elsewhere.
        for skill in self.skills():
            for doc in skill.rglob('*.md'):
                for target in LINK.findall(doc.read_text()):
                    if '://' in target:
                        continue
                    with self.subTest(f'{doc.relative_to(SKILLS)} -> {target}'):
                        path = (doc.parent / target).resolve()
                        self.assertTrue(path.exists())
                        self.assertTrue(path.is_relative_to(skill.resolve()))


if __name__ == '__main__':
    unittest.main()
