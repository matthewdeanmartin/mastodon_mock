"""Publish the same tour as the packaged server with a localhost launch link."""

from pathlib import Path
from shutil import copytree

from mkdocs.config.defaults import MkDocsConfig


def on_post_build(config: MkDocsConfig) -> None:
    """Copy the standalone HTML and assets into the documentation build."""
    source = Path(__file__).resolve().parents[1] / "mastodon_mock" / "product"
    target = Path(config.site_dir) / "product"
    copytree(source / "assets", target / "_product", dirs_exist_ok=True)
    page = (source / "index.html").read_text(encoding="utf-8")
    page = page.replace("{{console_url}}", "http://127.0.0.1:3000/_ui/")
    page = page.replace("{{console_label}}", "Open Mock Console on localhost")
    (target / "index.html").write_text(page, encoding="utf-8")
