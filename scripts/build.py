"""Build a portable native directory + ZIP on the current operating system."""

import importlib.metadata
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from embedded_toolkit import __version__  # noqa: E402


def main() -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--windowed",
            "--onedir",
            "--name",
            "EmbeddedToolkit",
            "--paths",
            str(ROOT / "src"),
            "--hidden-import",
            "embedded_toolkit.ui.calculation_pages",
            "--hidden-import",
            "embedded_toolkit.ui.firmware_pages",
            "--hidden-import",
            "embedded_toolkit.ui.communication_pages",
            "--collect-submodules",
            "serial.urlhandler",
            "--collect-submodules",
            "elftools",
            "--copy-metadata",
            "charset-normalizer",
            str(ROOT / "scripts" / "desktop_entry.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    output = ROOT / "dist" / "EmbeddedToolkit"
    for name in ("LICENSE", "README.md", "README.zh-CN.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, output / name)
    license_dir = output / "third-party-licenses"
    license_dir.mkdir(exist_ok=True)
    shutil.copytree(
        ROOT / "src" / "embedded_toolkit" / "resources" / "licenses",
        license_dir / "Qt",
        dirs_exist_ok=True,
    )
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if not python_license.exists():
        python_license = Path(sys.base_prefix) / "LICENSE"
    if not python_license.exists():
        raise FileNotFoundError("Python license not found; add it before distribution")
    shutil.copy2(python_license, license_dir / "Python-LICENSE.txt")
    shutil.copytree(ROOT / "docs", output / "docs", dirs_exist_ok=True)
    dependencies = {}
    for name in (
        "PySide6",
        "PySide6_Essentials",
        "PySide6_Addons",
        "shiboken6",
        "pyserial",
        "pyelftools",
        "intelhex",
        "regex",
        "charset-normalizer",
        "PyInstaller",
    ):
        distribution = importlib.metadata.distribution(name)
        dependencies[name] = distribution.version
        for file in distribution.files or []:
            if any(token in file.name.lower() for token in ("license", "copying", "notice")):
                source = Path(distribution.locate_file(file))
                if source.is_file():
                    destination = license_dir / name / str(file).replace("..", "_")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, destination)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    (output / "VERSION.json").write_text(
        json.dumps(
            {
                "version": __version__,
                "python": sys.version,
                "platform": platform.platform(),
                "dependencies": dependencies,
                "source_commit": revision.stdout.strip() if revision.returncode == 0 else None,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    archive = ROOT / "dist" / f"EmbeddedToolkit-{__version__}-{platform.system()}-x64"
    shutil.make_archive(str(archive), "zip", output.parent, output.name)
    print(f"Portable distribution: {archive}.zip")


if __name__ == "__main__":
    main()
