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

The packaging script copies installed dependency license/notice files into
`third-party-licenses/`. Qt's shared libraries remain separate and replaceable.
Preserve the bundled notices when redistributing. Qt sources, license texts and
relinking information are available from https://www.qt.io/licensing/open-source-lgpl-obligations
and https://code.qt.io/. Distributors must review their own LGPL obligations and
the license files of their actual build; this summary is not a complete license audit.
