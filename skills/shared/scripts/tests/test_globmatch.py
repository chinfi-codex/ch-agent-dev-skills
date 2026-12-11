#!/usr/bin/env python3
"""Unit tests for shared POSIX glob matching (globmatch.py)."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import globmatch


class GlobMatchTest(unittest.TestCase):
    def test_single_star_does_not_cross_slash(self):
        # Declared-scope gate: src/*.py must not admit nested src/auth/secret.py.
        self.assertEqual(globmatch.match_any("src/app.py", ["src/*.py"]), "src/*.py")
        self.assertIsNone(globmatch.match_any("src/auth/secret.py", ["src/*.py"]))
        self.assertIsNone(globmatch.match_any("src/a/b/c.py", ["src/*.py"]))

        # Anti-bloat forbid-added-globs: tests/*.py freezes flat root without blocking tests/unit/.
        self.assertEqual(globmatch.match_any("tests/root_leak.py", ["tests/*.py"]), "tests/*.py")
        self.assertIsNone(globmatch.match_any("tests/unit/test_good.py", ["tests/*.py"]))

        # Question mark matches a single non-slash character only.
        self.assertEqual(globmatch.match_any("src/a.py", ["src/?.py"]), "src/?.py")
        self.assertIsNone(globmatch.match_any("src//.py", ["src/?.py"]))

    def test_double_star_matches_zero_or_more_directories(self):
        self.assertEqual(globmatch.match_any("src/a.py", ["src/**"]), "src/**")
        self.assertEqual(globmatch.match_any("src/a/b/c.py", ["src/**"]), "src/**")
        self.assertIsNone(globmatch.match_any("src_extra/a.py", ["src/**"]))

        self.assertEqual(globmatch.match_any("test_foo.py", ["**/test_*"]), "**/test_*")
        self.assertEqual(globmatch.match_any("a/b/test_foo.py", ["**/test_*"]), "**/test_*")
        self.assertIsNone(globmatch.match_any("a/b/test_foo/bar.py", ["**/test_*"]))

        self.assertEqual(globmatch.match_any("a/b.py", ["a/**/b.py"]), "a/**/b.py")
        self.assertEqual(globmatch.match_any("a/x/y/b.py", ["a/**/b.py"]), "a/**/b.py")

        self.assertEqual(globmatch.match_any("secrets/key.pem", ["secrets/"]), "secrets/")
        self.assertIsNone(globmatch.match_any("secrets_backup/key.pem", ["secrets/"]))

    def test_character_classes_and_negation_never_match_slash(self):
        self.assertEqual(globmatch.match_any("src/a.py", ["src/[abc].py"]), "src/[abc].py")
        self.assertIsNone(globmatch.match_any("src/d.py", ["src/[abc].py"]))

        self.assertEqual(globmatch.match_any("src/d.py", ["src/[!abc].py"]), "src/[!abc].py")
        self.assertIsNone(globmatch.match_any("src/a.py", ["src/[!abc].py"]))
        self.assertIsNone(globmatch.match_any("src//.py", ["src/[!abc].py"]))
        self.assertIsNone(globmatch.match_any("src/a/b.py", ["src/[!x]b.py"]))

        # ASCII range .-0 spans '/' (47), but glob character classes must never match '/'.
        self.assertEqual(globmatch.match_any("a.b", ["a[.-0]b"]), "a[.-0]b")
        self.assertEqual(globmatch.match_any("a0b", ["a[.-0]b"]), "a[.-0]b")
        self.assertIsNone(globmatch.match_any("a/b", ["a[.-0]b"]))
        self.assertIsNone(globmatch.match_any("a/b", ["a[a/b]b"]))

        # Leading ']' inside a class is literal; unclosed '[' is literal.
        self.assertEqual(globmatch.match_any("a]b", ["a[]x]b"]), "a[]x]b")
        self.assertEqual(globmatch.match_any("a[b", ["a[b"]), "a[b")
        # Inverted range matches nothing cleanly without raising re.error.
        self.assertIsNone(globmatch.match_any("am", ["a[z-a]"]))

    def test_redos_collapse_and_lru_cache(self):
        globmatch.glob_to_regex.cache_clear()
        pattern = "**/**/**/**/**/**/**/**/**/**/**/target.py"
        path = "a/" * 40 + "miss.py"
        t0 = time.monotonic()
        self.assertIsNone(globmatch.match_any(path, [pattern]))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.05, f"collapsed glob took too long: {elapsed:.4f}s")

        # Repeated lookups hit the LRU cache and return the same compiled pattern object.
        first = globmatch.glob_to_regex("src/**/*.py")
        second = globmatch.glob_to_regex("src/**/*.py")
        self.assertIs(first, second)
        self.assertGreaterEqual(globmatch.glob_to_regex.cache_info().hits, 1)

        # Collapsing trailing **/** preserves matching semantics.
        self.assertEqual(globmatch.match_any("src/a/b.py", ["src/**/**/**"]), "src/**/**/**")
        self.assertEqual(globmatch.match_any("src/a/b.py", ["src/***"]), "src/***")

    def test_is_concrete_path(self):
        self.assertTrue(globmatch.is_concrete_path("src/app.py"))
        self.assertFalse(globmatch.is_concrete_path("src/*.py"))
        self.assertFalse(globmatch.is_concrete_path("src/[a].py"))
        self.assertFalse(globmatch.is_concrete_path("src/"))
        self.assertFalse(globmatch.is_concrete_path(""))


if __name__ == "__main__":
    unittest.main()
