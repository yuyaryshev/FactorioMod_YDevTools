"""Offline regression tests, including failure paths. No game or network."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from lupa.lua52 import LuaSyntaxError
from checks import changelog, dependencies, fast, locales, metadata
from lab import saved_and_disconnected, verify
from profile_mods import resolve, stage


class Checks(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.src = self.root / "mod"
        self.data = self.root / "data"
        self.meta = dict(name="sample", title="Sample", author="test", version="1.0.0",
                         factorio_version="2.1", dependencies=["base >= 2.1.1", "? optional"])
        self.write("mod/info.json", json.dumps(self.meta))
        self.write("data/base/info.json", '{"name":"base","version":"2.1.28","dependencies":[]}')
        self.write("mod/data-final-fixes.lua", "error('must only compile')")
        self.write("mod/locale/en/sample.cfg", "[test]\na=__1__")
        self.write("mod/changelog.txt", "-"*99 + "\nVersion: 1.0.0\n  Features:\n    - Hello\n")

    def write(self, file, text):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")

    def test_compile_only_and_isolated_tests(self):
        self.write("a.lua", "leak = true")
        self.write("b.lua", "assert(not leak)")
        fast(self.root, self.src, metadata(self.src), {"tests": ["a.lua", "b.lua"]}, True)
        self.write("mod/helper.lua", "local =")
        with self.assertRaises(LuaSyntaxError):
            fast(self.root, self.src, self.meta, {}, True)

    def test_structure(self):
        self.write("mod/info.json", json.dumps(dict(self.meta, name="../bad")))
        with self.assertRaises(ValueError):
            metadata(self.src)

    def test_locale(self):
        self.write("mod/locale/ru/test.cfg", "[test]\na=__2__")
        with self.assertRaisesRegex(ValueError, "placeholders"):
            locales(self.src)
        self.write("mod/locale/en/other.cfg", "[test]\na=__1__")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            locales(self.src)

    def test_changelog(self):
        with self.assertRaisesRegex(ValueError, "current version"):
            changelog(self.src, {"version":"1.0.1"})

    def test_bad_dependencies(self):
        for dep in ("sample", "base => 2.0.0", "abc  >= 1.2", "?"):
            with self.subTest(dep=dep), self.assertRaises(ValueError):
                list(dependencies(dict(self.meta, dependencies=[dep])))

    def test_conflict_and_version(self):
        for dep in ("! base", "base > 2.1.28", "? base = 2.1.0"):
            with self.subTest(dep=dep), self.assertRaises(ValueError):
                resolve(self.data, dict(self.meta, dependencies=[dep]), {}, [])

    def test_transitive_zip_and_pin(self):
        pool = self.root / "pool"
        pool.mkdir()
        for v in ("1.0.1", "1.0.2"):
            with ZipFile(pool / f"extra_{v}.zip", "w") as z:
                z.writestr("extra/info.json", json.dumps(dict(name="extra", version=v, dependencies=["~ lib"])))
        self.write("pool/lib/info.json", '{"name":"lib","version":"0.1.0"}')
        case = {"enable":["extra"]}
        with self.assertRaisesRegex(ValueError, "found 2"):
            resolve(self.data, self.meta, case, [pool])
        case.update(versions={"extra":"1.0.2"})
        mods = self.root / "lab/mods"
        mods.parent.mkdir()
        active = stage(self.root, self.src, self.meta, self.data, mods, {}, case, [pool], False)
        self.assertEqual(set(active), {"base", "sample", "extra", "lib"})
        self.assertTrue((mods / "extra_1.0.2.zip").is_file())
        self.assertFalse((mods / "mod-settings.dat").exists())
        self.assertFalse((mods / "ydev-probe/control.lua").exists())

    def test_verify_dump(self):
        raw = {"recipe":{"part":{"ingredients":[{"name":"iron"}]}},
               "technology":{"a":{"effects":[{"type":"unlock-recipe","recipe":"part"}]}},
               "item":{"iron":{"stack_size":50}}, "fluid":{}}
        verify(raw, {"expect":{"recipe/part/ingredients/0/name":"iron"}})
        for case in ({"absent":["recipe/part"]}, {"absentIngredients":{"part":["iron"]}},
                     {"expect":{"recipe/part/ingredients/0/name":"other"}}):
            with self.assertRaises(ValueError):
                verify(raw, case)
        raw["technology"]["a"]["prerequisites"] = ["missing"]
        with self.assertRaisesRegex(ValueError, "unknown prerequisite"):
            verify(raw, {})
        raw["item"].clear()
        with self.assertRaisesRegex(ValueError, "unknown item"):
            verify(raw, {})

    def test_partial_shutdown_is_not_success(self):
        world = self.root / "world.zip"
        with ZipFile(world, "w") as zip_file:
            zip_file.writestr("map/level.dat", "data")
        log = b"Quitting: remote-quit.\nSaving progress: 100.000000%\nto(Closed)"
        self.assertFalse(saved_and_disconnected(log, world))
        self.assertTrue(saved_and_disconnected(log + b"\nDeleting active scenario", world))


if __name__ == "__main__":
    unittest.main()
