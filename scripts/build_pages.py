"""Build the standalone GitHub Pages site without importing the server or MkDocs."""

from pathlib import Path
from shutil import copytree


def build(target: Path) -> None:
    """Write a new site with project-relative assets and a browser demo."""
    root = Path(__file__).resolve().parents[1]
    source = root / "mastodon_mock" / "product"
    target.mkdir(parents=True, exist_ok=False)
    copytree(source / "assets", target / "_product")
    copytree(root / "pages" / "demo", target / "demo")
    page = (source / "index.html").read_text(encoding="utf-8")
    values = {
        "demo_url": "demo/",
        "demo_label": "Try the demo →",
        "console_url": "http://127.0.0.1:3000/_ui/",
        "console_label": "Open Mock Console on localhost",
    }
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)
    if "{{" in page:
        raise ValueError("Unresolved product page placeholder")
    (target / "index.html").write_text(page, encoding="utf-8")


if __name__ == "__main__":
    build(Path("pages-dist"))
