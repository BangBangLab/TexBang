"""The templates a new project can start from, read from their manifests.

A template is a directory under `nexttex/templates/` holding the files a
project starts with and a `template.toml` saying what they are: the title
the chooser shows, which file leads, and whether the blank scaffold of a
`main.tex`, an empty `references.bib` and a `figures/` folder belongs with
it.  The manifest is never copied into a project.  The module is not called
`templates` so that its name and the directory's never stand for each
other.

A venue's template also names its class, the publisher's page, and the
TeX Live packages its first build needs, each with one file of its that
says whether it is here.  NextTex ships only its own skeleton; the class
comes from TeX Live, which is how a template whose licence allows it is
passed on without copying it.  `catalogue.toml` beside the templates
lists the guides: venues whose files carry no licence that lets anyone
pass them on, with the way to get them from their publisher.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import texpkg
from .paths import workspace
from .project import is_control_path
from .tools import ensure_tex_on_path

log = logging.getLogger(__name__)

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore

ROOT = Path(__file__).resolve().parent / "templates"
MANIFEST = "template.toml"
CATALOGUE = "catalogue.toml"
#: Files a template directory holds that are not the template's.
NOT_COPIED = frozenset({MANIFEST, ".gitkeep", ".DS_Store"})
#: Directory names inside a template tree that never belong in a new project.
IGNORED_DIRS = frozenset({".git", ".nexttex", ".agents", ".claude", ".vscode", ".github", "__pycache__"})
KINDS = ("xjtu", "conference", "journal", "general", "talk", "letter", "thesis")
DEFAULT_TEMPLATE = "xjtu-course-report"
ENGINES = frozenset({"", "pdflatex", "xelatex", "lualatex", "bangtex"})


def local_templates_root() -> Path:
    """Optional deployment-local templates directory (never tracked in git)."""
    configured = (os.environ.get("TEXBANG_LOCAL_TEMPLATES_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return workspace() / "local-templates"


class ManifestError(ValueError):
    """A template's manifest is missing something or names a wrong thing."""


@dataclass(frozen=True)
class Template:
    name: str
    title: str
    kind: str
    order: int
    lead: str = "main.tex"
    scaffold: bool = True
    venue: str = ""
    summary: str = ""
    cls: str = ""
    source: str = ""
    licence: str = ""
    #: TeX Live package to the file of its that says whether it is here.
    needs: dict = field(default_factory=dict)
    #: TeX Live package to the version last compared with its source.
    checked: dict = field(default_factory=dict)
    #: Optional TeX engine to select for new projects (e.g. "xelatex").
    engine: str = ""
    #: True when the venue's primary class/style ships inside the template folder.
    bundled: bool = False
    #: True when loaded from the deployment-local template directory.
    local: bool = False
    #: Actual template directory on disk (shipped or deployment-local).
    directory: Path = field(default=ROOT, repr=False, compare=False)

    def as_dict(self, missing: list[str] | None) -> dict:
        return {
            "name": self.name, "title": self.title, "kind": self.kind,
            "venue": self.venue, "summary": self.summary, "class": self.cls,
            "source": self.source, "missing": missing,
        }


@dataclass(frozen=True)
class Guide:
    name: str
    title: str
    kind: str
    venue: str
    official: str
    steps: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "name": self.name, "title": self.title, "kind": self.kind,
            "venue": self.venue, "official": self.official, "steps": list(self.steps),
        }


def _read(directory: Path, *, local: bool = False) -> Template:
    path = directory / MANIFEST
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"{directory.name} has no {MANIFEST}") from None
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"{directory.name}/{MANIFEST}: {error}") from None
    for key in ("title", "kind", "order"):
        if key not in data:
            raise ManifestError(f"{directory.name}/{MANIFEST} has no {key}")
    if data["kind"] not in KINDS:
        raise ManifestError(f"{directory.name}: kind {data['kind']!r} is not one of {KINDS}")
    engine = str(data.get("engine", "")).strip().lower()
    if engine not in ENGINES:
        raise ManifestError(f"{directory.name}: engine {engine!r} is not one of {sorted(e for e in ENGINES if e)}")
    template = Template(
        name=directory.name,
        title=str(data["title"]),
        kind=data["kind"],
        order=int(data["order"]),
        lead=str(data.get("lead", "main.tex")),
        scaffold=bool(data.get("scaffold", True)),
        venue=str(data.get("venue", "")),
        summary=str(data.get("summary", "")),
        cls=str(data.get("class", "")),
        source=str(data.get("source", "")),
        licence=str(data.get("licence", "")),
        needs={str(k): str(v) for k, v in data.get("needs", {}).items()},
        checked={str(k): str(v) for k, v in data.get("checked", {}).items()},
        engine=engine,
        bundled=bool(data.get("bundled", False)),
        local=local,
        directory=directory,
    )
    for package in template.checked:
        if package not in template.needs:
            raise ManifestError(f"{directory.name} checks {package}, which it does not need")
    raw_lead = template.lead.strip()
    if (
        not raw_lead
        or raw_lead.startswith(("/", "\\"))
        or "\x00" in raw_lead
        or any(part in (".", "..") for part in raw_lead.replace("\\", "/").split("/"))
    ):
        raise ManifestError(f"{directory.name} has invalid lead path {template.lead!r}")
    lead_path = directory / raw_lead
    try:
        resolved_dir = directory.resolve()
        resolved_lead = lead_path.resolve()
        lead_inside = resolved_lead.is_relative_to(resolved_dir) and resolved_lead != resolved_dir
    except OSError:
        lead_inside = False
    if not lead_inside or lead_path.is_symlink() or not lead_path.is_file():
        raise ManifestError(f"{directory.name} leads with {template.lead}, which it does not have")
    return template


def _scan_root(root: Path, *, local: bool = False) -> list[Template]:
    if not root.is_dir():
        return []
    found: list[Template] = []
    for p in sorted(root.iterdir()):
        if not p.is_dir() or p.name.startswith(".") or p.name in IGNORED_DIRS:
            continue
        if local:
            try:
                found.append(_read(p, local=True))
            except (ManifestError, OSError) as exc:
                log.warning("Skipping broken local template %s: %s", p, exc)
        else:
            found.append(_read(p, local=False))
    return found


@functools.lru_cache(maxsize=None)
def _templates_cached(root: Path, extra_root: Path | None) -> tuple[Template, ...]:
    by_name: dict[str, Template] = {}
    for item in _scan_root(root, local=False):
        by_name[item.name] = item
    if extra_root is not None and extra_root.is_dir() and extra_root.resolve() != root.resolve():
        for item in _scan_root(extra_root, local=True):
            by_name[item.name] = item
    return tuple(sorted(by_name.values(), key=lambda t: (t.order, t.name)))


def templates(root: Path = ROOT, extra_root: Path | None = None) -> tuple[Template, ...]:
    """Every template, in the chooser's order, combining shipped templates with
    any deployment-local templates under `local_templates_root()`."""
    if root == ROOT and extra_root is None:
        candidate = local_templates_root()
        extra_root = candidate if candidate.is_dir() else None
    return _templates_cached(root, extra_root)


def _templates_uncached(root: Path = ROOT) -> tuple[Template, ...]:
    return tuple(sorted(_scan_root(root, local=False), key=lambda t: (t.order, t.name)))


templates.__wrapped__ = _templates_uncached  # type: ignore[attr-defined]


def get(name: str, root: Path = ROOT) -> Template | None:
    return next((t for t in templates(root) if t.name == name), None)


def files(name: str, root: Path = ROOT) -> list[Path]:
    """The files a template copies into a project, in a stable order."""
    template = get(name, root) if root == ROOT else None
    source = template.directory if template is not None else root / name
    try:
        resolved_source = source.resolve()
    except OSError:
        return []
    out: list[Path] = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.name in NOT_COPIED:
            continue
        rel = path.relative_to(source)
        rel_parts = rel.parts
        if any(part in IGNORED_DIRS or part.startswith(".") for part in rel_parts[:-1]):
            continue
        if is_control_path(rel.as_posix()):
            continue
        try:
            if not path.resolve().is_relative_to(resolved_source):
                continue
        except OSError:
            continue
        out.append(path)
    return out


@functools.lru_cache(maxsize=None)
def guides(root: Path = ROOT) -> tuple[Guide, ...]:
    """The venues NextTex cannot ship, from `catalogue.toml`."""
    path = root / CATALOGUE
    if not path.is_file():
        return ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"{CATALOGUE}: {error}") from None
    found = []
    for entry in data.get("guide", []):
        for key in ("name", "title", "kind", "official", "steps"):
            if key not in entry:
                raise ManifestError(f"a guide in {CATALOGUE} has no {key}")
        if entry["kind"] not in KINDS:
            raise ManifestError(f"guide {entry['name']}: kind {entry['kind']!r} is not one of {KINDS}")
        if not str(entry["official"]).startswith("https://"):
            raise ManifestError(f"guide {entry['name']}: the official page must be https")
        found.append(Guide(
            name=str(entry["name"]), title=str(entry["title"]), kind=entry["kind"],
            venue=str(entry.get("venue", "")), official=str(entry["official"]),
            steps=tuple(str(step) for step in entry["steps"]),
        ))
    return tuple(found)


#: The answer kpsewhich gave for each file, kept until a package is
#: installed: `None` when there is no kpsewhich to ask. On MiKTeX the
#: answer is the package manager's instead, in `_miktex`.
_found: set[str] | None = None
_miktex: tuple[set[str], set[str]] | None = None
_asked = False
TIMEOUT = 10


def forget() -> None:
    """Ask the TeX again next time; a package was just installed."""
    global _found, _miktex, _asked
    _found, _miktex, _asked = None, None, False
    _templates_cached.cache_clear()


def _present(names: list[str]) -> set[str] | None:
    """Which of these files this TeX can find, asked of kpsewhich once
    for all of them, or `None` when there is no kpsewhich, as on a
    machine with no TeX at all."""
    # NEXTTEX_KPSEWHICH names another, as NEXTTEX_TLMGR does for the
    # package manager: `tests/fake_kpsewhich.py` in the browser tier.
    kpsewhich = os.environ.get("NEXTTEX_KPSEWHICH", "").strip()
    if not kpsewhich:
        ensure_tex_on_path()
        kpsewhich = shutil.which("kpsewhich") or ""
    if not kpsewhich:
        return None
    try:
        done = subprocess.run(
            [kpsewhich, *names], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    # kpsewhich prints a path for each file it finds and nothing for the
    # rest, and exits 1 when any is missing, so the output is the answer.
    return {Path(line.strip()).name for line in done.stdout.splitlines() if line.strip()}


def missing(template: Template) -> list[str] | None:
    """The packages this template needs that the TeX lacks, in the order
    the manifest names them; `[]` when it has them all, and `None` when
    there is no way to tell.

    When the TeX cannot say but a package manager is there, every package
    is named: installing one that is present costs a moment, while naming
    none left an acm project on MiKTeX failing its first build.
    """
    global _found, _miktex, _asked
    if not template.needs:
        return []
    kind, path = texpkg.manager_here()
    if not _asked:
        if kind == "miktex":
            _miktex = texpkg.miktex_packages(path)
        if _miktex is None:
            wanted = sorted({f for t in templates() for f in t.needs.values()})
            _found = _present(wanted) if kind not in ("miktex", "mpm") else None
        _asked = True
    if _miktex is not None:
        # A name MiKTeX does not know would fail the whole install; the
        # build names whatever file it was for.
        have, known = _miktex
        return [p for p in template.needs if p in known and p not in have]
    if _found is None:
        return list(template.needs) if kind else None
    return [package for package, file in template.needs.items() if file not in _found]
