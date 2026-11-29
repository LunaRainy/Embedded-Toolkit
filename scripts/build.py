"""Build a portable native directory + ZIP on the current operating system."""

import ast
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from embedded_toolkit import __version__  # noqa: E402


def prune_optional_qt_plugins(output: Path) -> list[str]:
    """Remove explicitly unused Qt features and Windows OS DLLs from generated bundles only."""
    output = Path(output).resolve(strict=True)
    if (
        output.name != "EmbeddedToolkit"
        or output.parent.name not in ("Windows", "Linux")
        or output.parent.parent.name != "dist"
        or not output.is_relative_to((ROOT / "dist").resolve())
    ):
        raise ValueError("Pruning is restricted to dist/{Windows,Linux}/EmbeddedToolkit")
    internal = output / "_internal"
    if not internal.is_dir() or internal.resolve().parent != output:
        raise ValueError("Generated bundle _internal directory is missing or outside the bundle")
    library = re.compile(
        r"(?:lib)?Qt6(?:VirtualKeyboard(?:Qml)?|Pdf(?:Widgets)?)(?:\.dll|\.so(?:\.\d+)*)$",
        re.IGNORECASE,
    )
    plugins = {
        "qtvirtualkeyboardplugin.dll",
        "libqtvirtualkeyboardplugin.so",
        "qpdf.dll",
        "libqpdf.so",
    }
    removed = []
    records = []
    sources = {}
    analysis = ROOT / "build" / output.parent.name / "EmbeddedToolkit/Analysis-00.toc"
    if analysis.is_file():

        def find_sources(value):
            if isinstance(value, (list, tuple)):
                if len(value) == 3 and value[2] == "BINARY" and isinstance(value[0], str):
                    sources[value[0].replace("\\", "/")] = value[1]
                else:
                    for child in value:
                        find_sources(child)

        find_sources(ast.literal_eval(analysis.read_text(encoding="utf-8")))

    def public_source(value):
        value = str(value).replace("\\", "/")
        for prefix, label in (
            (str(ROOT), "<repository>"),
            (str(ROOT.parent.parent), "<workspace>"),
            (sys.base_prefix, "<python-runtime>"),
        ):
            prefix = prefix.replace("\\", "/")
            value = value.replace(prefix, label)
            if re.match(r"^[A-Za-z]:/", prefix):
                value = value.replace(f"/mnt/{prefix[0].lower()}/{prefix[3:]}", label)
        if "CodexPrimaryRuntime" in value and "/dependencies/" in value:
            value = "<tool-runtime>" + value[value.index("/dependencies/") :]
        return value

    for path in sorted(internal.rglob("*")):
        system_dll = output.parent.name == "Windows" and (
            path.name.lower() == "ucrtbase.dll"
            or path.name.lower().startswith("api-ms-win-")
            and path.suffix.lower() == ".dll"
        )
        if not system_dll and not library.fullmatch(path.name) and path.name.lower() not in plugins:
            continue
        if not path.is_file() and not path.is_symlink():
            continue
        # Check the parent separately: unlinking a symlink removes only this in-bundle link.
        if not path.parent.resolve().is_relative_to(output):
            raise ValueError(f"Refusing to prune outside the generated bundle: {path}")
        relative = path.relative_to(output).as_posix()
        record = {"path": relative, "symlink": path.is_symlink()}
        record["reason"] = (
            "Windows 10/11 supplies UCRT and API-set contracts"
            if system_dll
            else "Unused virtual keyboard or PDF image functionality"
        )
        source = sources.get(relative.removeprefix("_internal/"))
        if source is None and path.is_symlink():
            resolved = path.resolve()
            if resolved.is_relative_to(internal):
                source = sources.get(resolved.relative_to(internal).as_posix())
        if source:
            record["build_source"] = public_source(source)
        if path.is_symlink():
            record["link_target"] = os.readlink(path)
        else:
            if not path.resolve().is_relative_to(output):
                raise ValueError(f"Refusing to prune outside the generated bundle: {path}")
            with path.open("rb") as stream:
                record["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        path.unlink()
        removed.append(relative)
        records.append(record)
    report = output / "PRUNED_OPTIONAL_QT_COMPONENTS.json"
    if records or not report.exists():
        report.write_text(
            json.dumps(
                {
                    "reason": "Drop unused Qt features and Windows OS runtime copies",
                    "removed": records,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return removed


def copy_runtime_licenses(output: Path, system: str | None = None) -> None:
    """Copy common and actual-platform runtime notices without mixing them into Qt notices."""
    source = ROOT / "src/embedded_toolkit/resources/runtime-licenses"
    target = Path(output) / "third-party-licenses/Runtime"
    if not source.is_dir():
        raise FileNotFoundError("Bundled runtime license resources are missing")
    target.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        if path.is_file():
            shutil.copy2(path, target / path.name)
    for folder in ("common", system or platform.system()):
        if (source / folder).is_dir():
            shutil.copytree(source / folder, target / folder, dirs_exist_ok=True)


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
    prune_optional_qt_plugins(output)
    for name in ("LICENSE", "README.md", "README.zh-CN.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, output / name)
    license_dir = output / "third-party-licenses"
    license_dir.mkdir(exist_ok=True)
    copy_runtime_licenses(output)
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
