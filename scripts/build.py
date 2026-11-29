"""Build a portable native directory + ZIP on the current operating system."""

import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from embedded_toolkit import __version__  # noqa: E402


def create_archive(output: Path, archive: Path) -> None:
    """Keep portable archives readable and executable without WSL's 0777 defaults."""
    with zipfile.ZipFile(Path(str(archive) + ".zip"), "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(output.rglob("*")):
            relative = str(path.relative_to(output.parent)).replace("\\", "/")
            info = zipfile.ZipInfo.from_file(path, relative, strict_timestamps=False)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            executable = (
                path.name in ("EmbeddedToolkit", "EmbeddedToolkit.exe") or ".so" in path.name
            )
            if path.is_dir():
                info.external_attr = (0o40755 << 16) | 0x10
                bundle.writestr(info, b"")
            else:
                info.external_attr = (0o100755 if executable else 0o100644) << 16
                with path.open("rb") as source, bundle.open(info, "w") as destination:
                    shutil.copyfileobj(source, destination, length=1024 * 1024)


def main() -> None:
    # Keep native builds separate when Windows and WSL share this checkout.
    native_dist = ROOT / "dist" / platform.system()
    system_binaries = []
    if platform.system() == "Linux":
        folders = [
            *(Path(path) for path in os.environ.get("LD_LIBRARY_PATH", "").split(":") if path),
            Path("/lib/x86_64-linux-gnu"),
            Path("/usr/lib/x86_64-linux-gnu"),
        ]
        for name in ("libOpenGL.so.0", "libGLdispatch.so.0"):
            library = next((folder / name for folder in folders if (folder / name).is_file()), None)
            if library is None:
                raise FileNotFoundError(f"Missing {name}; install libopengl0 and libglvnd0")
            system_binaries.extend(["--add-binary", f"{library}:."])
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
            "--distpath",
            str(native_dist),
            "--workpath",
            str(ROOT / "build" / platform.system()),
            "--specpath",
            str(ROOT / "build" / platform.system()),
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
            *system_binaries,
            str(ROOT / "scripts" / "desktop_entry.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    output = native_dist / "EmbeddedToolkit"
    for name in ("LICENSE", "README.md", "README.zh-CN.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, output / name)
    license_dir = output / "third-party-licenses"
    license_dir.mkdir(exist_ok=True)
    shutil.copytree(
        ROOT / "src" / "embedded_toolkit" / "resources" / "licenses",
        license_dir / "Qt",
        dirs_exist_ok=True,
    )
    python_license = next(
        (
            path
            for path in (
                Path(sys.base_prefix) / "LICENSE.txt",
                Path(sys.base_prefix) / "LICENSE",
                Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
            )
            if path.exists()
        ),
        None,
    )
    if python_license is None:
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
    create_archive(output, archive)
    print(f"Portable distribution: {archive}.zip")


if __name__ == "__main__":
    main()
