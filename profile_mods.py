"""Resolve a small allowlist against bundled mods and local mod pools."""
import json
from pathlib import Path
import re
import shutil
from zipfile import ZipFile

from checks import EXCLUDED, NAME, OPS, dependencies, read, version

PROBE = "ydev-probe"


def locate(name, pools, pin):
    if not re.fullmatch(NAME, name):
        raise ValueError(f"unsupported dependency name {name!r}")
    matches = []
    for pool in pools:
        for path in pool.iterdir():
            if path.is_dir() and path.name == name:
                info = json.loads(read(path / "info.json"))
            elif path.is_file() and re.fullmatch(re.escape(name) + r"_\d+\.\d+\.\d+\.zip", path.name):
                with ZipFile(path) as archive:
                    entries = [n for n in archive.namelist() if n.count("/") == 1 and n.endswith("/info.json")]
                    if len(entries) != 1:
                        raise ValueError(f"expected one mod in {path}")
                    info = json.loads(archive.read(entries[0]).decode("utf-8-sig"))
                if path.stem != name + "_" + info["version"]:
                    raise ValueError(f"unexpected archive version in {path}")
            else:
                continue
            if info["name"] != name:
                raise ValueError(f"unexpected mod name in {path}")
            if pin is None or pin == info["version"]:
                matches.append((info, path))
    if len(matches) != 1:
        raise ValueError(f"{name} ({pin or 'any'}): expected one source, found {len(matches)}. "
                         "Check --pool or pin versions.")
    return matches[0]


def resolve(data, info, case, pools):
    builtins = {p.parent.name: json.loads(read(p)) for p in data.glob("*/info.json")
                if p.parent.name != "core"}
    game = builtins["base"]["version"].rsplit(".", 1)[0]
    pins = case.get("versions", {})
    enabled, sources = {}, {}
    target = info["name"]
    if target in builtins or target in ("core", PROBE):
        raise ValueError(f"reserved mod name {target}")
    queue = ["base", target, *case.get("enable", [])]
    for name in queue:
        if name in enabled:
            continue
        if name == target:
            meta = info
        elif name in builtins:
            meta = builtins[name]
        else:
            meta, sources[name] = locate(name, pools, pins.get(name))
        if meta.get("factorio_version", game) != game:
            raise ValueError(f"{name}: factorio_version does not match engine {game}")
        version(meta["version"])
        enabled[name] = meta
        for flag, dep, _, _ in dependencies(meta):
            if flag in (None, "~"):
                queue.append(dep)
    for name, pin in pins.items():
        if enabled.get(name, {}).get("version") != pin:
            raise ValueError(f"{name} {pin} is not enabled")
    for name, meta in enabled.items():
        for flag, dep, op, val in dependencies(meta):
            if dep not in enabled:
                continue
            actual = enabled[dep]["version"]
            matches = not op or OPS[op](version(actual), version(val))
            if matches == (flag == "!"):
                raise ValueError(f"{name} requires {flag or ''} {dep} {op or ''} {val or ''}, got {actual}")
    return builtins, {k: m["version"] for k, m in enabled.items()}, sources


def copy_mod(src, dest, exclude=()):
    def ignore(folder, names):
        return [n for n in names if n in EXCLUDED
                or (Path(folder) / n).relative_to(src).as_posix() in exclude]
    shutil.copytree(src, dest, ignore=ignore)


def literal(value):
    if type(value) not in (bool, str, int, float):
        raise ValueError("startup overrides must be scalar")
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def stage(root, src, info, data, mods, suite, case, pools, integration):
    bundled, versions, sources = resolve(data, info, case, pools)
    mods.mkdir()
    target = mods / info["name"]
    copy_mod(src, target, suite.get("exclude", []))
    if "overlay" in suite:
        art = root / suite["overlay"]
        shutil.copytree(art / "graphics", target / "graphics", dirs_exist_ok=True)
        shutil.copyfile(art / "thumbnail.png", target / "thumbnail.png")
    for name, path in sources.items():
        if path.is_dir():
            copy_mod(path, mods / name)
        else:
            shutil.copyfile(path, mods / path.name)
    probe = mods / PROBE
    probe.mkdir()
    config = dict(name=PROBE, version="0.1.0", title="YDev test probe", author="YDev",
                  factorio_version=info["factorio_version"], dependencies=sorted(versions))
    (probe / "info.json").write_text(json.dumps(config), encoding="utf8")
    names = sorted(set(bundled) | set(versions) | {PROBE})
    items = [dict(name=n, enabled=n in versions or n == PROBE) for n in names]
    (mods / "mod-list.json").write_text(json.dumps({"mods": items}), encoding="utf8")
    changes = ["local function override(key, value)",
               "  for kind, defs in pairs(data.raw) do",
               "    local s = defs[key]",
               "    if s and s.setting_type == 'startup' then",
               "      assert(type(s.default_value) == type(value), key)",
               "      s.default_value = value",
               "      return",
               "    end",
               "  end",
               "  error('Unknown startup setting: '..key)",
               "end"]
    checks = [f"assert(mods[{literal(n)}] == {literal(v)}, {literal(n)})" for n, v in versions.items()]
    for key, value in case.get("startup", {}).items():
        changes.append(f"override({literal(key)}, {literal(value)})")
        checks.append(f"assert(settings.startup[{literal(key)}].value == {literal(value)}, {literal(key)})")
    checks.append("log('YDEV_FINAL_OK')")
    (probe / "settings-final-fixes.lua").write_text("\n".join(changes), encoding="utf8")
    (probe / "data-final-fixes.lua").write_text("\n".join(checks), encoding="utf8")
    if integration:
        shutil.copyfile(Path(__file__).with_name("probe.lua"), probe / "control.lua")
    return versions
