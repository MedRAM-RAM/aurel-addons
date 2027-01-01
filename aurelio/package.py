"""Build independent Stremio services. Never package local settings or credentials."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT.parent / "out"


def build(name, output=OUTPUT):
    output.mkdir(exist_ok=True, parents=True)
    archive = output / f"aurelio-{name}.zip"
    files = [ROOT / "README.md", ROOT / "run.py", ROOT / "common.py", ROOT / name / "manifest.json"]
    files.extend(sorted((ROOT / name).glob("*.py")))
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        for file in files:
            zip_file.write(file, file.relative_to(ROOT))
    return archive


if __name__ == "__main__":
    for addon in ("sources", "library"):
        print(build(addon))
