"""Run the native engine in a fresh profile. Never attach to an existing server."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from zipfile import ZipFile

from checks import metadata, read
from profile_mods import copy_mod, stage

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def lookup(raw, path):
    obj = raw
    for key in path.split("/"):
        obj = obj[int(key)] if isinstance(obj, list) else obj[key]
    return obj


def verify(raw, case):
    recipes, techs = raw["recipe"], raw["technology"]
    if not recipes or not techs:
        raise ValueError("empty dump")
    items = {name for group in raw.values() for name, obj in group.items() if "stack_size" in obj}
    for name, recipe in recipes.items():
        for field in ("ingredients", "results"):
            for entry in recipe.get(field, []):
                kind = entry.get("type", "item")
                if entry["name"] not in (raw["fluid"] if kind == "fluid" else items):
                    raise ValueError(f"{name}: unknown {kind} {entry['name']} in {field}")
    for name, tech in techs.items():
        for parent in tech.get("prerequisites", []):
            if parent not in techs:
                raise ValueError(f"{name}: unknown prerequisite {parent}")
        for effect in tech.get("effects", []):
            if effect["type"] == "unlock-recipe" and effect["recipe"] not in recipes:
                raise ValueError(f"{name}: unknown recipe {effect['recipe']}")
    for path, expected in case.get("expect", {}).items():
        try:
            actual = lookup(raw, path)
        except (KeyError, IndexError) as error:
            raise ValueError(f"missing path {path}") from error
        if actual != expected or isinstance(actual, bool) != isinstance(expected, bool):
            raise ValueError(f"{path}: expected {expected!r}, got {str(actual)[:200]}")
    for path in case.get("absent", []):
        group, name = path.split("/")
        if name in raw[group]:
            raise ValueError(f"unexpected {path}")
    for name, forbidden in case.get("absentIngredients", {}).items():
        for entry in recipes[name]["ingredients"]:
            if entry["name"] in forbidden:
                raise ValueError(f"{name}: unexpected {entry['name']}")
    print(f"{len(recipes)} recipes, {len(techs)} technologies")


def launch(cmd, lab, label, timeout):
    output = lab / (label + ".log")
    with output.open("wb") as log:
        result = subprocess.run(cmd, cwd=lab, stdout=log, stderr=subprocess.STDOUT,
                                timeout=timeout, creationflags=HIDDEN)
    if result.returncode or "YDEV_FINAL_OK" not in read(lab / "factorio-current.log"):
        raise RuntimeError(f"{label} failed ({result.returncode})\n{read(output)[-1200:]}")


def run_case(root, src, info, suite, case, args):
    if unknown := case.keys() - {"versions", "enable", "startup", "expect", "absent",
                                "absentIngredients", "uc_info", "benchmark"}:
        raise ValueError(f"unknown case options {unknown}")
    game = Path(args.game).resolve()
    exe = game / ("bin/x64/factorio.exe" if os.name == "nt" else "bin/x64/factorio")
    data = game / "data"
    lab = Path(tempfile.mkdtemp(prefix="ydev-")).resolve()
    print("Temporary profile", lab, flush=True)
    mods = lab / "mods"
    integration = args.level == "integration"
    versions = stage(root, src, info, data, mods, suite, case, args.pool, integration)
    bench = case.get("benchmark") if integration else None
    if bench:
        fixture = root / bench["mod"]
        test = metadata(fixture)
        versions[test["name"]] = test["version"]
        copy_mod(fixture, mods / test["name"])
        listing = json.loads(read(mods / "mod-list.json"))
        listing["mods"].append(dict(name=test["name"], enabled=True))
        (mods / "mod-list.json").write_text(json.dumps(listing), encoding="utf8")
    (lab / "manifest.json").write_text(json.dumps(dict(versions=versions, case=case), indent=2))
    (lab / "saves").mkdir()
    cfg = lab / "config.ini"
    cfg.write_text(f"[path]\nread-data={data.as_posix()}\nwrite-data={lab.as_posix()}\n", encoding="utf8")
    cmd = [str(exe), "-c", str(cfg), "--mod-directory", str(mods)]
    if integration:
        world = lab / "map.zip"
        launch(cmd + ["--create", str(world), "--map-gen-seed", "45128"], lab, "create", args.timeout)
        if bench:
            launch(cmd + ["--benchmark", str(world), "--benchmark-ticks", str(bench["ticks"])],
                   lab, "benchmark", args.timeout)
            if not bench["marker"] or bench["marker"] not in read(lab / "factorio-current.log"):
                raise ValueError(f"benchmark did not produce {bench['marker']}")
            print("benchmark", bench["marker"], flush=True)
        server(cmd, world, data, lab, versions, case, args)
    else:
        launch(cmd + ["--dump-data"], lab, "dump", args.timeout)
        dumps = lab / "script-output"
        raw = json.loads(read(dumps / "data-raw-dump.json"))
        raw["settings"] = json.loads(read(dumps / "mod-settings-dump.json"))
        verify(raw, case)
    if not args.keep and lab.parent == Path(tempfile.gettempdir()).resolve() and lab.name.startswith("ydev-"):
        shutil.rmtree(lab)


def port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def quit_server(tcp, password):
    # The MCP provider is deliberately read-only. Only the launcher can stop its child.
    with socket.create_connection(("127.0.0.1", tcp), timeout=3) as sock, sock.makefile("rb") as stream:
        def send(kind, text):
            body = struct.pack("<ii", 1, kind) + text.encode() + b"\0\0"
            sock.sendall(struct.pack("<i", len(body)) + body)
        send(3, password)
        for _ in range(2):
            size, = struct.unpack("<i", stream.read(4))
            if not 10 <= size <= 4096:
                break
            response = stream.read(size)
            if struct.unpack_from("<ii", response) == (1, 2):
                send(2, "/quit")
                return
        raise RuntimeError("failed to authenticate for shutdown")


def saved_and_disconnected(log, world):
    markers = (b"Quitting: remote-quit.", b"Saving progress: 100.000000%", b"to(Closed)",
               b"Deleting active scenario")
    if not all(marker in log for marker in markers):
        return False
    with ZipFile(world) as archive:
        return bool(archive.namelist()) and archive.testzip() is None


def server(cmd, world, data, lab, versions, case, args):
    settings = json.loads(read(data / "server-settings.example.json"))
    settings.update(name="YDev local", visibility={"public": False, "lan": False},
                    auto_pause=False, require_user_verification=False, autosave_interval=0)
    config = lab / "server.json"
    config.write_text(json.dumps(settings), encoding="utf8")
    password = secrets.token_hex(24)
    tcp = port(socket.SOCK_STREAM)
    launch_args = cmd + ["--start-server", str(world), "--server-settings", str(config),
                         "--bind", f"127.0.0.1:{port(socket.SOCK_DGRAM)}",
                         "--rcon-bind", f"127.0.0.1:{tcp}", "--rcon-password", password]
    out = lab / "server.log"
    with out.open("wb") as log, subprocess.Popen(
            launch_args, cwd=lab, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, creationflags=HIDDEN) as process:
        legacy = os.name == "nt" and versions["base"] in ("2.0.72", "2.0.73")
        cleaned = False
        try:
            deadline = time.monotonic() + args.timeout
            while process.poll() is None and time.monotonic() < deadline:
                if b"Starting RCON interface" in out.read_bytes():
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError(f"server not ready, check {out}")
            payload = dict(connection=dict(port=tcp, password=password), versions=versions,
                           uc=case.get("uc_info", False))
            probe = Path(__file__).resolve().with_name("probe.mjs")
            subprocess.run([args.node, str(probe), str(Path(args.mcp).resolve())],
                           input=json.dumps(payload).encode(), timeout=45, check=True,
                           creationflags=HIDDEN)
            if process.poll() is not None:
                raise RuntimeError(f"server exited during test, check {out}")
        finally:
            if process.poll() is None:
                try:
                    quit_server(tcp, password)
                    process.wait(timeout=10 if legacy else 25)
                except subprocess.TimeoutExpired:
                    # These Windows builds can stall after closing a saved game.
                    # Never treat a partial save, unconfirmed disconnect or strict run as success.
                    if args.strict or not legacy or not saved_and_disconnected(out.read_bytes(), world):
                        raise RuntimeError(f"shutdown timeout, check {out}") from None
                    cleaned = True
                    print("WARN legacy server stalled after save and disconnect; stopping own child")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
        if process.returncode and not cleaned:
            raise RuntimeError(f"server exited with {process.returncode}, check {out}")
