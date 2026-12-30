"""Offline checks. Only explicitly selected, trusted unit tests run as Lua."""
from collections import Counter
from contextlib import chdir
import json
import operator
from pathlib import Path
import re

NAME = r"[A-Za-z0-9_-]+"
VERSION = r"\d+\.\d+\.\d+"
OPS = {"=": operator.eq, ">": operator.gt, "<": operator.lt,
       ">=": operator.ge, "<=": operator.le}
EXCLUDED = {".git", ".lab", ".venv", "node_modules", "__pycache__"}


def read(path):
    return path.read_text(encoding="utf-8-sig")


def version(s):
    if not re.fullmatch(VERSION, s):
        raise ValueError(f"expected x.y.z version, got {s!r}")
    return tuple(map(int, s.split(".")))


def dependencies(info):
    entries = info.get("dependencies", ["base"])
    if not isinstance(entries, list):
        raise ValueError("dependencies must be a list")
    seen = set()
    for dep in entries:
        # Legacy dependency names may include spaces.
        match = re.fullmatch(r"\s*(\(\?\)|[?~!+])?\s*([\w.-]+(?: [\w.-]+)*)"
                             r"\s*(?:(>=|<=|=|>|<)\s*(" + VERSION + r"))?\s*", dep)
        if not match:
            raise ValueError(f"invalid dependency {dep!r}")
        flag, name, op, target = match.groups()
        if name in seen or name == info["name"]:
            raise ValueError(f"duplicate/self dependency: {name}")
        seen.add(name)
        yield flag, name, op, target


def metadata(src):
    info = json.loads(read(src / "info.json"))
    for key in ("name", "title", "author", "factorio_version", "version"):
        if not isinstance(info.get(key), str) or not info[key].strip():
            raise ValueError(f"{src}: missing {key}")
    if not re.fullmatch(NAME, info["name"]) or not re.fullmatch(r"\d+\.\d+", info["factorio_version"]):
        raise ValueError("invalid mod name or factorio_version")
    version(info["version"])
    list(dependencies(info))
    return info


def locales(src):
    languages = {}
    for path in sorted((src / "locale").rglob("*.cfg")):
        if path.parent.parent != src / "locale":
            raise ValueError(f"expected locale/<language>/*.cfg: {path}")
        keys = languages.setdefault(path.parent.name, {})
        section = ""
        for i, line in enumerate(read(path).splitlines(), 1):
            line = line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if re.fullmatch(r"\[[^\[\]]+\]", line):
                section = line[1:-1]
                continue
            key, sep, value = line.partition("=")
            full = (section, key.strip())
            if not key.strip() or not sep or full in keys:
                raise ValueError(f"{path}:{i}: invalid or duplicate {full}")
            keys[full] = Counter(re.findall(r"__(\d+)__", value))
    if "en" not in languages:
        return ["no English locale"]
    for lang, keys in languages.items():
        diff = [k for k in keys.keys() | languages["en"].keys()
                if keys.get(k) != languages["en"].get(k)]
        if diff:
            raise ValueError(f"{lang}: keys or placeholders differ from en: {sorted(diff)[:8]}")
    return []


def changelog(src, info):
    path = src / "changelog.txt"
    if not path.exists():
        return ["no changelog.txt"]
    lines = read(path).splitlines()
    versions = []
    for i, line in enumerate(lines):
        if line.startswith("Version:"):
            if not i or lines[i-1] != "-" * 99 or not line.startswith("Version: "):
                raise ValueError(f"changelog.txt:{i+1}: expected 99 hyphens then Version: x.y.z")
            versions.append(version(line[9:]))
    if (not versions or versions[0] != version(info["version"])
            or versions != sorted(set(versions), reverse=True)):
        raise ValueError("changelog.txt: expected current version first and decreasing versions")
    return []


def fast(root, src, info, suite, strict):
    from lupa.lua52 import LuaRuntime
    files = [p for p in sorted(src.rglob("*.lua"))
             if not EXCLUDED.intersection(p.relative_to(src).parts)
             and p.relative_to(src).as_posix() not in suite.get("exclude", [])]
    if not any(p.parent == src and re.fullmatch(
            r"(?:(data|settings)(-updates|-final-fixes)?|control)\.lua", p.name) for p in files):
        raise ValueError("no Lua entry point (expected a code mod)")
    lua = LuaRuntime()
    for path in files:
        lua.compile(read(path), name="@" + str(path), mode="t")
    warnings = locales(src) + changelog(src, info)
    for warning in warnings:
        print("WARN", warning)
    if strict and warnings:
        raise ValueError("strict checks failed")
    print(f"{info['name']} {info['version']}: {len(files)} Lua files")
    with chdir(root):
        for test in suite.get("tests", []):
            # A separate VM avoids cross-test package.loaded and global state.
            vm = LuaRuntime()
            vm.globals().package.path = "./?.lua;mod/?.lua;std/?.lua"
            for key, fixture in suite.get("fixtures", {}).items():
                vm.globals()[key] = read(root / fixture)
            vm.execute(read(root / test), name="@" + test, mode="t")
            print("PASS", test)
