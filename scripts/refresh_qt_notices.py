"""Developer-only download of official Qt notices. Never called by the application.

Stores plain text, without executable HTML or remote assets, for offline bundles.
"""

import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src" / "embedded_toolkit" / "resources" / "licenses"
BASE = "https://doc.qt.io/qt-6/"


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "nav", "footer"):
            self.hidden += 1
        if not self.hidden and tag in ("p", "div", "li", "pre", "br", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "nav", "footer"):
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and tag in ("p", "div", "li", "pre", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "EmbeddedToolkit-license-audit"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def save_notice(url):
    html = fetch(url)
    article = re.search(r"<article\b[^>]*>(.*?)</article>", html, re.DOTALL)
    parser = PlainText()
    parser.feed(article.group(1) if article else html)
    plain = re.sub(r"\n[ \t\r]*\n(?:[ \t\r]*\n)+", "\n\n", "".join(parser.parts)).strip()
    name = (
        "Qt-for-Python-third-party.txt"
        if "qtforpython" in url
        else url.rsplit("/", 1)[1].replace(".html", ".txt")
    )
    (OUTPUT / name).write_text(f"Official source: {url}\n\n{plain}\n", encoding="utf-8")
    return name


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    index = fetch(BASE + "licenses-used-in-qt.html")
    links = sorted(
        set(
            re.findall(
                r'href="((?:qtcore|qtgui|qtwidgets|qtnetwork|qtdbus|qtsvg|qtprintsupport)'
                r'-attribution-[^"#]+\.html)"',
                index,
            )
        )
    )
    if not links:
        raise ValueError("Qt attribution links were not found; inspect upstream structure")
    urls = [BASE + link for link in links]
    urls += ["https://doc.qt.io/qtforpython-6/licenses.html"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        names = sorted(pool.map(save_notice, urls))
    (OUTPUT / "SOURCES.txt").write_text(
        "Qt upstream notices for the Qt Core/Gui/Widgets/Network/DBus/Svg/PrintSupport "
        "families. Some listed components may not be included in a specific native build.\n"
        "Review actual build libraries before public distribution.\n\n"
        + "\n".join(urls)
        + "\n\nGNU license texts:\n"
        "https://www.gnu.org/licenses/lgpl-3.0.txt\n"
        "https://www.gnu.org/licenses/gpl-3.0.txt\n"
        "https://www.gnu.org/licenses/old-licenses/gpl-2.0.txt\n",
        encoding="utf-8",
    )
    print(f"Stored {len(names)} official attribution pages as inert text")


if __name__ == "__main__":
    main()
