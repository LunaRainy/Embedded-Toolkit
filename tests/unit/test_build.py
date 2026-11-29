import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def builder():
    path = Path(__file__).resolve().parents[2] / "scripts/build.py"
    spec = importlib.util.spec_from_file_location("toolkit_build_resources", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pruning_rejects_fake_dist_outside_repository(builder, tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(builder, "ROOT", root)
    outside = tmp_path / "other/dist/Windows/EmbeddedToolkit/_internal"
    outside.mkdir(parents=True)
    original = outside / "Qt6Pdf.dll"
    original.write_bytes(b"do not touch outside root")
    with pytest.raises(ValueError, match="restricted"):
        builder.prune_optional_qt_plugins(outside.parent)
    assert original.read_bytes() == b"do not touch outside root"


def test_pruning_only_authorized_optional_qt_and_windows_os_components(
    builder, tmp_path, monkeypatch
):
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    output = tmp_path / "dist/Windows/EmbeddedToolkit"
    internal = output / "_internal/PySide6"
    internal.mkdir(parents=True)
    removed = [
        "Qt6VirtualKeyboard.dll",
        "Qt6Pdf.dll",
        "qpdf.dll",
        "ucrtbase.dll",
        "api-ms-win-crt-runtime-l1-1-0.dll",
    ]
    retained = ["Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Qml.dll", "VCRUNTIME140.dll", "MSVCP140.dll"]
    for name in removed + retained:
        (internal / name).write_bytes(name.encode())
    paths = builder.prune_optional_qt_plugins(output)
    assert {Path(path).name for path in paths} == set(removed)
    assert {path.name for path in internal.iterdir()} == set(retained)
    report = json.loads((output / "PRUNED_OPTIONAL_QT_COMPONENTS.json").read_text())
    assert len(report["removed"]) == len(removed)
    assert builder.prune_optional_qt_plugins(output) == []
    assert json.loads((output / "PRUNED_OPTIONAL_QT_COMPONENTS.json").read_text()) == report


def test_prune_provenance_does_not_publish_machine_paths(builder, tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    output = tmp_path / "dist/Windows/EmbeddedToolkit"
    (output / "_internal").mkdir(parents=True)
    (output / "_internal/ucrtbase.dll").write_bytes(b"fixture")
    analysis = tmp_path / "build/Windows/EmbeddedToolkit/Analysis-00.toc"
    analysis.parent.mkdir(parents=True)
    analysis.write_text(
        repr(
            [
                (
                    "ucrtbase.dll",
                    "C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.fake/"
                    "dependencies/native/libheif/bin/ucrtbase.dll",
                    "BINARY",
                )
            ]
        )
    )
    builder.prune_optional_qt_plugins(output)
    report = json.loads((output / "PRUNED_OPTIONAL_QT_COMPONENTS.json").read_text())
    assert report["removed"][0]["build_source"] == (
        "<tool-runtime>/dependencies/native/libheif/bin/ucrtbase.dll"
    )


def test_linux_prune_preserves_needed_libraries(builder, tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    output = tmp_path / "dist/Linux/EmbeddedToolkit"
    internal = output / "_internal/PySide6/Qt/lib"
    internal.mkdir(parents=True)
    (internal / "libQt6VirtualKeyboardQml.so.6").write_bytes(b"optional")
    (internal / "libQt6Quick.so.6").write_bytes(b"required")
    (internal / "ucrtbase.dll").write_bytes(b"not a Linux pruning rule")
    assert len(builder.prune_optional_qt_plugins(output)) == 1
    assert (internal / "libQt6Quick.so.6").exists()
    assert (internal / "ucrtbase.dll").exists()


def test_runtime_license_copy_only_common_target_platform_and_all_manifests(
    builder, tmp_path, monkeypatch
):
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    source = tmp_path / "src/embedded_toolkit/resources/runtime-licenses"
    for folder in ("common", "Windows", "Linux"):
        (source / folder).mkdir(parents=True)
        (source / folder / "copyright.txt").write_text(folder)
    (source / "README.md").write_text("scope")
    (source / "UPSTREAM-SOURCES.json").write_text("{}")
    (source / "SOURCES.json").write_text("{}")
    output = tmp_path / "output"
    builder.copy_runtime_licenses(output, "Linux")
    target = output / "third-party-licenses/Runtime"
    assert {path.name for path in target.iterdir()} == {
        "README.md",
        "UPSTREAM-SOURCES.json",
        "SOURCES.json",
        "common",
        "Linux",
    }
    assert (target / "Linux/copyright.txt").read_text() == "Linux"
    assert not (target / "Windows").exists()
