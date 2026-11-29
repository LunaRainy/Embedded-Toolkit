# Native runtime notices

This directory supplements the existing Qt and installed Python-package notices.
It preserves actual upstream license/copyright text and maps reviewed native
build inputs to notice files. It is not a complete legal audit or a statement
that every distributor obligation has been discharged.

`scripts/build.py` copies `common` plus the target platform folder to
`third-party-licenses/Runtime`, along with the top-level provenance manifests.
The original installed Python license remains `../Python-LICENSE.txt`. Existing
Qt/GNU texts and 51 Qt family notices remain in `../Qt/`.

## Reviewed artifacts and evidence

- Python: CPython 3.12.13, python-build-standalone build `20260728`.
- `SOURCES.json`: hashes of the exact notice files committed here.
- `GITHUB-SOURCES.json`: official tagged text/source-header URLs.
- `UPSTREAM-SOURCES.json`: official source archives, pinned archive SHA-256,
  extracted notice members, Microsoft runtime license and additional Qt pages.
- `Linux/BUNDLED-LIBRARIES.json`: 91 actual system ELF inputs mapped to 82 Ubuntu
  binary packages; exact versions, artifact/source hashes, copyright file and
  referenced common-license files. No system-library input in this bounded
  mapping pass remained unmatched.
- `Windows/BUNDLED-LIBRARIES.json`: actual native runtime DLL/PYD inputs,
  build provenance, resource versions, hashes and applicable notice files.
  Entries marked excluded are the OS DLL copies removed during packaging.

Machine-specific installation/workspace prefixes are replaced by placeholders.
The original build manifests remain local development evidence, outside this
public notice set. File hashes refer to the reviewed artifacts, before optional
component pruning; a future build must regenerate/review its own mapping.

## Components retained in the portable bundles

| Component | Windows evidence | Linux evidence | Notice location |
| --- | --- | --- | --- |
| Microsoft VC runtime | DLL resource 14.44.35211; Python/PySide/Shiboken inputs | Not bundled | `Windows/Microsoft-VC-Runtime-2015-2022-License.*`; Python's additional Windows conditions |
| OpenSSL | Runtime/resource 3.5.7 | Python runtime 3.5.7; system shared 3.0.2 package separately mapped | `common/OpenSSL-3.5.7-LICENSE.txt`; Linux package copyright |
| libffi | Source-deps 3.4.2 pinned by the Windows builder | Builder 3.4.6; system shared 3.4.2 separately mapped | Platform-specific libffi notices |
| liblzma | 5.8.3 from the pinned Windows build recipe | Python static 5.8.3; system shared 5.2.5 separately mapped | Common 0BSD text; Linux package copyright |
| bzip2 | 1.0.8, also in installed Python license | 1.0.8 in builtin `_bz2` | `common/bzip2-1.0.8-LICENSE.txt` |
| libmpdec | Runtime 2.5.1 | Runtime 4.0.0 | Platform-specific notices |
| Expat | Runtime 2.7.4 | Runtime 2.8.2; system shared library separately mapped | Platform-specific notices |
| zlib | Runtime 1.3.2 | Python runtime 1.3.2; system shared library separately mapped | Common zlib text; Linux package copyright |
| ICU | Not present as a separate ICU library | Actual wheel libraries report 73.2 | `Linux/ICU-73.2-LICENSE.txt` |
| libedit/ncurses/SQLite/libuuid | Not separate inputs in this Windows artifact | Builtin Python modules in monolithic libpython | Linux source-archive notices |
| GTK/GLib/Kerberos/systemd/crypto/X11/OpenGL and other system ELF dependencies | Not applicable | Actual package versions in Linux mapping | Linux package copyright files and referenced `common-licenses` |
| Qt Qml/Quick/Wayland libraries | Retained where collected | Retained where collected | Existing Qt texts plus `common/Qt-declarative-wayland/` for the additional indexed Qml/Quick attributions |

The Python incorporated notices cover the actual runtime's Mersenne Twister,
SipHash24, strtod/dtoa, cfuhash and asyncio origins. The HACL notice is preserved
verbatim from the CPython 3.12.13 C-source license header. Windows and Unix native
versions differ; the Windows mapping does not assume the Unix dependency table
is identical.

The published libuuid 1.0.3 archive's `COPYING` references a documentation file
absent from that archive. We preserve that original notice and the complete BSD
license/copyright comments from the library source files, excluding test code.
Archive identity is checked against the pinned upstream SHA-256.

## Explicit packaging exclusions and limits of this review

The application has no virtual-keyboard or PDF-image feature. Packaging removes
the optional VirtualKeyboard plugin/modules and qpdf/QtPdf binaries, recording
their paths, hashes or symlink targets, source provenance and removal reason in
`PRUNED_OPTIONAL_QT_COMPONENTS.json`. QtPdf's exclusion is for unused functionality
and bundle size; it is not described as a GPL-only module.

Windows packages target Windows 10/11 and use the OS UCRT/API-set contracts.
The accidentally collected `ucrtbase.dll` and `api-ms-win-*.dll` copies are
excluded; Python/PySide/Shiboken's VC runtime 140/MSVCP libraries remain.
This does not establish Windows 10 runtime testing; platform validation is
recorded separately in the project's validation report.

The collection checked actual packaged libraries, upstream licenses and package
copyright records. It does not evaluate every licensing option, source-offer or
relinking obligation, patents, export rules, or future changes in dependencies.
Distributors must review the exact artifacts and applicable original terms.
