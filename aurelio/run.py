"""Run one local Stremio addon. Each addon has a separate address, key and settings file."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys

from common import Server, home

ROOT = Path(__file__).resolve().parent


def defaults(name):
    value = {"bind": "127.0.0.1", "port": 7080 if name == "sources" else 7081,
             "key": secrets.token_urlsafe(24)}
    if name == "library":
        value["aurelio_manifest"] = ""
    else:
        value.update(stream=True, subtitles=True, aurel_manifest="", jellyfin=None,
                     sub_langs=["ara", "eng"], sub_max=12, sub_budget=9, sub_hi="any",
                     sub_osv3=True, sub_addons=[], subdl_key="", wyzie_key="",
                     subsource_key="", oscom_key="")
    return value


def load_addon(name, settings):
    manifest = json.loads((ROOT / name / "manifest.json").read_text(encoding="utf-8"))
    if name == "library":
        from library import Library
        if not settings.get("aurelio_manifest"):
            raise ValueError("Set aurelio_manifest to the URL from Watch on other devices.")
        addon = Library(settings)
    else:
        from sources import Sources
        addon = Sources(settings)
        manifest["resources"] = addon.resources
        if len(addon.resources) == 1:
            manifest["name"] = "Aurelio " + addon.resources[0].title()
    return addon, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("addon", choices=["sources", "library"])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--init", action="store_true", help="Create a private config without overwriting one")
    group.add_argument("--link", action="store_true", help="Display the private install link")
    args = parser.parse_args()
    config = ROOT / args.addon / "config.json"
    if args.init:
        if not config.parent.is_dir():
            parser.error("This package does not contain that addon.")
        try:
            fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            parser.error("Config already exists. Edit it in place.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(defaults(args.addon), f, indent=2)
            f.write("\n")
        print(f"Edit {config} before starting the addon.")
        return
    if not config.is_file():
        parser.error(f"First run python3 run.py {args.addon} --init")
    try:
        settings = json.loads(config.read_text(encoding="utf-8"))
        addr, port, key = settings["bind"], settings["port"], settings["key"]
        if not home(addr) or not 1 <= port <= 65535:
            raise ValueError("Invalid address.")
        addon, manifest = load_addon(args.addon, settings)
    except (LookupError, TypeError, ValueError, AttributeError):
        parser.error(f"Check {config}. Use numeric local addresses and the settings in README.md.")
    if args.link:
        print(f"http://{addr}:{port}/{key}/manifest.json")
        return
    try:
        server = Server((addr, port), addon, key, manifest)
    except (OSError, ValueError):
        parser.error("Cannot start. Check the local IP, port and private addon key.")
    with server:
        print(f"{manifest['name']} listening on {addr}:{port}. Keep this process running.", flush=True)
        if sys.stdout.isatty():
            print("Private install link", server.public + "/manifest.json")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
