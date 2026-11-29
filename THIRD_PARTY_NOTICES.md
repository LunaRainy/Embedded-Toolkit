# Third-party notices

Embedded Toolkit source is MIT licensed. Dependencies retain their own licenses.
No commercial license is required for the open-source configurations used here.

| Dependency | Upstream license |
| --- | --- |
| Python | PSF License |
| PySide6 / Shiboken6 / Qt | LGPLv3 / GPLv3 and Qt third-party notices; distributed shared libraries |
| pyserial | BSD-3-Clause |
| pyelftools | Public domain / Unlicense |
| intelhex | BSD-3-Clause |
| regex | Apache-2.0 AND CNRI-Python |
| charset-normalizer | MIT |
| pytest / pytest-qt / Ruff | MIT |
| pytest-cov | MIT |
| coverage.py | Apache-2.0 |
| PyInstaller | GPL-2.0-or-later with bootloader exception |

The packaging script copies installed dependency license/notice files, Python's
license, GNU LGPL/GPL texts, and 51 upstream Qt attribution pages as inert text
into `third-party-licenses/`. Sources are recorded in `Qt/SOURCES.txt`.
The developer-only `scripts/refresh_qt_notices.py` refreshes these notices;
the application never downloads notices or executes HTML. Qt's shared libraries
remain separate and replaceable.
Additional native notices are in `third-party-licenses/Runtime`: common and
platform-specific Python dependencies, Microsoft VC runtime terms, ICU,
additional Qt Qml/Quick attributions, and copyright records mapping 91 actual
Linux system libraries to 82 Ubuntu packages. `Runtime/SOURCES.json` records
notice hashes; the platform mappings record the reviewed binary versions.
Unused virtual-keyboard/PDF plugins and Windows OS runtime copies are excluded
by the build script; the portable directory records the exact removals in
`PRUNED_OPTIONAL_QT_COMPONENTS.json`. These records describe the reviewed build;
future builds need their own inventory review.
Preserve the bundled notices when redistributing. Qt sources, license texts and
relinking information are available from https://www.qt.io/licensing/open-source-lgpl-obligations
and https://code.qt.io/. The upstream Qt for Python license description is
https://doc.qt.io/qtforpython-6/licenses.html. Distributors must review their own LGPL obligations and
the license files of their actual build; this summary is not a complete license audit.
