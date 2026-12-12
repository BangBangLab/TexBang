"""Offline asset staging, cached CJK font subsetting, and fast ZIP packaging for HTML builds."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

from fontTools import subset
from fontTools.ttLib import TTFont

CJK_RE = re.compile(
    r"[\u2e80-\u312f\u31a0-\u31ef\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U000323af]"
)
_FONT_URL_RE = re.compile(r"url\('([a-z0-9-]+\.(?:otf|woff2))'\)")
_MAX_CJK_CACHE_FILES = 64
_CJK_DROP_TABLES = ["DSIG", "GPOS", "GSUB", "GDEF", "BASE", "VORG", "vmtx", "vhea"]

_STATIC_ZIP_LOCK = threading.Lock()
_AR5IV_CSS_LOCK = threading.Lock()


def link_or_copy(source: Path, destination: Path) -> None:
    """Hardlink a read-only asset when possible, falling back to copying."""
    try:
        if destination.exists():
            destination.unlink()
        os.link(source, destination)
        return
    except OSError:
        pass
    shutil.copyfile(source, destination)


def _prune_cache(cache_dir: Path, suffix: str, limit: int) -> None:
    """Keep only the `limit` most recently modified cached files with `suffix`."""
    try:
        entries = [
            (entry.stat().st_mtime, entry)
            for entry in cache_dir.iterdir()
            if entry.is_file() and entry.name.endswith(suffix)
        ]
    except OSError:
        return
    if len(entries) <= limit:
        return
    entries.sort(key=lambda item: item[0], reverse=True)
    for _mtime, entry in entries[limit:]:
        try:
            entry.unlink(missing_ok=True)
        except OSError:
            continue


def _font_subset_options() -> subset.Options:
    """Fast subsetting options tuned for static CJK reading fonts."""
    return subset.Options(
        desubroutinize=False,
        hinting=False,
        layout_features=[],
        drop_tables=list(_CJK_DROP_TABLES),
        notdef_outline=False,
        recalc_bounds=False,
        recalc_timestamp=False,
    )


def subset_cjk_font(
    source_otf: Path,
    characters: set[str],
    destination: Path,
    cache_dir: Path | None = None,
) -> None:
    """Write a subsetted CJK font for `characters`, reusing a disk cache when available."""
    ordered = "".join(sorted(characters))
    cached: Path | None = None
    if cache_dir is not None:
        try:
            st = source_otf.stat()
            key_material = f"cjk-v1\0{st.st_size}:{st.st_mtime_ns}\0{ordered}".encode("utf-8")
            key = hashlib.sha256(key_material).hexdigest()[:24]
            cache_dir.mkdir(parents=True, exist_ok=True)
            cached = cache_dir / f"cjk-{key}.otf"
            if cached.is_file() and cached.stat().st_size > 0:
                try:
                    os.utime(cached, None)
                except OSError:
                    pass
                link_or_copy(cached, destination)
                return
        except OSError:
            cached = None

    options = _font_subset_options()
    if cached is not None:
        fd, tmp_name = tempfile.mkstemp(dir=cached.parent, prefix=".cjk-", suffix=".otf")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with TTFont(source_otf, lazy=True) as font:
                subsetter = subset.Subsetter(options=options)
                subsetter.populate(text=ordered)
                subsetter.subset(font)
                font.save(tmp_path)
            os.replace(tmp_path, cached)
            _prune_cache(cached.parent, ".otf", _MAX_CJK_CACHE_FILES)
            link_or_copy(cached, destination)
            return
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    with TTFont(source_otf, lazy=True) as font:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(text=ordered)
        subsetter.subset(font)
        font.save(destination)


def _inline_css_fonts(css_file: Path, fonts_dir: Path) -> str:
    """Inline referenced `.woff2`/`.otf` fonts as base64 data URIs for offline ZIPs."""
    def replace_match(match: re.Match[str]) -> str:
        font = fonts_dir / match[1]
        mime = "font/woff2" if font.suffix == ".woff2" else "font/otf"
        encoded = base64.b64encode(font.read_bytes()).decode("ascii")
        return f"url('data:{mime};base64,{encoded}')"

    return _FONT_URL_RE.sub(replace_match, css_file.read_text(encoding="utf-8"))


def ensure_static_fonts_zip(fonts_dir: Path, cache_dir: Path, stamp: bytes) -> Path | None:
    """Return a cached ZIP containing the pre-compressed inline `omnitex-fonts/fonts.css`."""
    fonts_css = fonts_dir / "fonts.css"
    if not fonts_css.is_file():
        return None
    key = hashlib.sha256(b"fonts-base-v1\0" + stamp + fonts_css.read_bytes()).hexdigest()[:20]
    target = cache_dir / f"fonts-base-{key}.zip"
    if target.is_file():
        return target
    with _STATIC_ZIP_LOCK:
        if target.is_file():
            return target
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=cache_dir, prefix=".fonts-base-", suffix=".zip")
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                css = _inline_css_fonts(fonts_css, fonts_dir)
                with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as zipped:
                    zipped.writestr("omnitex-fonts/fonts.css", css)
                os.replace(tmp_path, target)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            return target
        except OSError:
            return None


def extract_ar5iv_css(binary: Path, env: dict[str, str], cache_dir: Path) -> Path | None:
    """Extract and cache the bundled `ar5iv.css` once per `latexml_oxide` binary."""
    if not binary.is_file():
        return None
    try:
        st = binary.stat()
    except OSError:
        return None
    key = hashlib.sha256(f"ar5iv-css-v1\0{binary}\0{st.st_size}:{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:20]
    target = cache_dir / f"ar5iv-{key}.css"
    if target.is_file() and target.stat().st_size > 0:
        return target
    with _AR5IV_CSS_LOCK:
        if target.is_file() and target.stat().st_size > 0:
            return target
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="texbang-ar5iv-css-") as tmp:
                stage = Path(tmp)
                src = stage / "probe.tex"
                site = stage / "site"
                site.mkdir()
                src.write_text("\\documentclass{article}\\begin{document}x\\end{document}\n", encoding="utf-8")
                cmd = [
                    str(binary),
                    "--format=html5",
                    "--css=ar5iv.css",
                    "--nodefaultresources",
                    "--nocache",
                    "--nographicimages",
                    "--nobibtex",
                    f"--source={src.name}",
                    f"--dest={site / 'index.html'}",
                    f"--log={stage / 'probe.log'}",
                ]
                subprocess.run(
                    cmd,
                    cwd=stage,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=False,
                )
                css_file = site / "ar5iv.css"
                if not css_file.is_file():
                    return None
                fd, tmp_name = tempfile.mkstemp(dir=cache_dir, prefix=".ar5iv-", suffix=".css")
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    shutil.copyfile(css_file, tmp_path)
                    os.replace(tmp_path, target)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
                return target
        except (OSError, subprocess.SubprocessError):
            return None


class PageResources(HTMLParser):
    """Verify render-time resources without treating bibliography hyperlinks as assets."""

    def __init__(self, page: Path, site: Path, error_cls: type[Exception]):
        super().__init__()
        self.page = page
        self.site = site
        self.error_cls = error_cls

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in {"img", "script", "source"}:
            url = attributes.get("src")
        elif tag == "link" and "stylesheet" in (attributes.get("rel") or "").split():
            url = attributes.get("href")
        else:
            return
        if not url or url.startswith("data:"):
            return
        target = urlsplit(url)
        path = (self.page.parent / unquote(target.path)).resolve()
        if target.scheme or target.netloc or not path.is_relative_to(self.site) or not path.is_file():
            raise self.error_cls(f"The exported page needs an unavailable offline resource: {url}")


def _ensure_stylesheet_link(html: str, href: str) -> str:
    """Insert a stylesheet `<link>` before `</head>` if not already referenced."""
    if f'href="{href}"' in html or f"href='{href}'" in html:
        return html
    return html.replace("</head>", f'<link rel="stylesheet" href="{href}" type="text/css"></head>', 1)


def pack_site(
    site: Path,
    archive: Path,
    profile: list[str],
    *,
    fonts_dir: Path,
    cache_dir: Path | None,
    fonts_stamp: bytes,
    render_page: Callable[[str, str], str],
    error_cls: type[Exception],
) -> None:
    """Rewrite HTML pages for offline fonts, stage font assets, verify links, and build `website.zip`."""
    font_styles = [
        arg.removeprefix("--css=")
        for arg in profile
        if arg.startswith("--css=") and arg.endswith("/ar5iv-fonts.min.css")
    ]
    fonts = site / "omnitex-fonts"
    fonts.mkdir(exist_ok=True)
    chinese: set[str] = set()
    pages = sorted(site.rglob("*.html"))

    for page in pages:
        html = page.read_text(encoding="utf-8")
        prefix = os.path.relpath(fonts, page.parent).replace(os.sep, "/")
        characters = set(CJK_RE.findall(html))
        chinese.update(characters)
        replaced_font = False
        for url in font_styles:
            if url in html:
                html = html.replace(url, prefix + "/fonts.css")
                replaced_font = True
        if not replaced_font:
            html = _ensure_stylesheet_link(html, prefix + "/fonts.css")
        if characters:
            html = _ensure_stylesheet_link(html, prefix + "/cjk.css")
        page.write_text(render_page(html, page.relative_to(site).as_posix()), encoding="utf-8")

    cjk_cache = (cache_dir / "cjk-fonts") if cache_dir is not None else None
    for asset in fonts_dir.iterdir():
        if asset.name.startswith("cjk") and not chinese:
            continue
        if asset.name == "cjk-sc.otf":
            subset_cjk_font(asset, chinese, fonts / asset.name, cache_dir=cjk_cache)
        else:
            link_or_copy(asset, fonts / asset.name)

    for page in pages:
        parser = PageResources(page, site, error_cls)
        parser.feed(page.read_text(encoding="utf-8"))
        parser.close()

    base_zip = (
        ensure_static_fonts_zip(fonts_dir, cache_dir / "web-assets", fonts_stamp)
        if cache_dir is not None
        else None
    )
    if base_zip is not None and (fonts / "fonts.css").is_file():
        shutil.copyfile(base_zip, archive)
        mode = "a"
        skip_static_fonts_css = True
    else:
        mode = "w"
        skip_static_fonts_css = False

    with zipfile.ZipFile(archive, mode, zipfile.ZIP_DEFLATED, compresslevel=5) as zipped:
        for file in sorted(site.rglob("*")):
            if not file.is_file() or file.is_symlink():
                continue
            relative = file.relative_to(site)
            if file.parent != fonts or file.suffix not in {".css", ".woff2", ".otf"}:
                zipped.write(file, relative)
            elif file.suffix == ".css":
                if skip_static_fonts_css and file.name == "fonts.css":
                    continue
                zipped.writestr(relative.as_posix(), _inline_css_fonts(file, fonts))
