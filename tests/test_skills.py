"""Every skill follows the Agent Skills specification (agentskills.io), the
format Claude Code, Codex, OpenCode, pi and omp read: so a skill directory
works when linked into any of their skills roots, not only through the
Claude Code plugin."""
import json
import re
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / 'skills'
# The spec's frontmatter fields; harnesses reject or ignore others.
FIELDS = {'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'}
LINK = re.compile(r'\]\(([^)#\s]+)(?:#[^)]*)?\)')


# Characters a YAML plain scalar cannot start with.
INDICATORS = tuple('-?:,[]{}#&*!|>\'"%@`')


def scalar(raw):
    """A one-line YAML scalar's value, as a strict parser (pi's `yaml`) reads
    it; ValueError where it reads something else. Plain scalars must not hold
    `: ` (a nested mapping) or ` #` (a comment), which lenient parsers accept."""
    if raw.startswith('"'):
        if not raw.endswith('"') or len(raw) < 2:
            raise ValueError(f'unterminated double-quoted scalar: {raw}')
        return json.loads(raw)  # the escapes a one-line description needs are JSON's
    if raw.startswith("'"):
        if not raw.endswith("'") or len(raw) < 2:
            raise ValueError(f'unterminated single-quoted scalar: {raw}')
        return raw[1:-1].replace("''", "'")
    if raw.startswith(INDICATORS) or ': ' in raw or ' #' in raw or raw.endswith(':'):
        raise ValueError(f'not a plain YAML scalar, quote it: {raw[:60]}')
    return raw


def frontmatter(text):
    """The top-level `key: value` pairs between the leading --- lines, raw."""
    if not text.startswith('---\n'):
        return None
    block = text[4:text.index('\n---\n', 4)]
    return dict(line.split(': ', 1) for line in block.splitlines()
                if line and not line.startswith((' ', '\t')))


class ScalarTest(unittest.TestCase):
    def test_strict_yaml_scalars(self):
        self.assertEqual(scalar('plain text, no colon'), 'plain text, no colon')
        self.assertEqual(scalar('"a: b \\"c\\""'), 'a: b "c"')
        self.assertEqual(scalar("'it''s: fine'"), "it's: fine")
        for bad in ('a transaction: a script', 'text # comment', '- item', '"open', 'key:'):
            with self.subTest(bad), self.assertRaises(ValueError):
                scalar(bad)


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
                for key in ('name', 'description'):
                    try:
                        meta[key] = scalar(meta[key])
                    except ValueError as exc:
                        self.fail(f'{key}: {exc}')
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
