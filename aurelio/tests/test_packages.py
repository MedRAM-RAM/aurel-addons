"""Start each zip in isolation with no checkout or real service credentials."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from zipfile import ZipFile

from package import build
from test_library import ask


class PackageTest(unittest.TestCase):
    def test_packages(self):
        for name in ("sources", "library"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                root = Path(directory)
                with ZipFile(build(name, root)) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertFalse(any(p.endswith("config.json") for p in archive.namelist()))
                    self.assertNotIn("sources/streams.py", archive.namelist())
                    archive.extractall(root)
                command = [sys.executable, "run.py", name]
                subprocess.run(command + ["--init"], check=True, cwd=root, capture_output=True)
                config = root / name / "config.json"
                if os.name == "posix":
                    self.assertFalse(config.stat().st_mode & 0o077)
                settings = json.loads(config.read_text())
                self.assertNotEqual(subprocess.run(command + ["--init"], cwd=root, capture_output=True).returncode, 0)
                self.assertEqual(json.loads(config.read_text()), settings)
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    settings["port"] = probe.getsockname()[1]
                if name == "library":
                    settings["aurelio_manifest"] = "http://127.0.0.1:7071/test/manifest.json"
                else:
                    self.assertFalse({"stream", "jellyfin", "subtitles"} & settings.keys())
                    settings["aurel_manifest"] = "http://127.0.0.1:7070/test/manifest.json"
                config.write_text(json.dumps(settings))
                link = subprocess.check_output(command + ["--link"], cwd=root, text=True).strip()
                with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                    try:
                        for _ in range(100):
                            if process.poll() is not None:
                                self.fail("Packaged service exited during startup")
                            try:
                                code, _, data = ask(link)
                                break
                            except ConnectionRefusedError:
                                time.sleep(0.03)
                        else:
                            self.fail("Packaged service did not start")
                        self.assertEqual(code, 200)
                        manifest = json.loads(data)
                        if name == "library":
                            self.assertIn("stream", manifest["resources"])
                            self.assertIn("subtitles", manifest["resources"])
                        else:
                            self.assertEqual(manifest["resources"], ["subtitles"])
                        self.assertEqual(bool(manifest["catalogs"]), name == "library")
                    finally:
                        process.terminate()
                        out, err = process.communicate(timeout=5)
                        self.assertNotIn(settings["key"].encode(), out + err)
