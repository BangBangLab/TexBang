"""Pin preview gestures to the PDF and SyncTeX pair displayed by the reader."""
from pathlib import Path
from urllib.parse import quote as url_quote

from fastapi import HTTPException

from nexttex.compile import ProjectPaths
from server.pdf_splits import stamp as file_stamp


def _pdf_etag(jobname: str, mtime_ns: int, size: int) -> str:
    # Jobnames distinguish documents behind the same route. Escape them so
    # Unicode, spaces and literal percent signs have distinct ASCII tags.
    return f'W/"{url_quote(jobname, safe="")}-{mtime_ns}-{size}"'


_PDF_VERSION_CHANGED = "The PDF has changed. Try again on the current preview."


def _pdf_map_version(paths: ProjectPaths, pdf: Path, etag: str) -> tuple[list[int], list[int]] | None:
    version = file_stamp(pdf)
    if version is None:
        raise HTTPException(409, _PDF_VERSION_CHANGED)
    _, _, size, mtime_ns, _ = version
    if _pdf_etag(paths.jobname, mtime_ns, size) != etag:
        raise HTTPException(409, _PDF_VERSION_CHANGED)
    mapping = file_stamp(paths.kept_synctex if pdf == paths.kept_pdf else paths.synctex)
    return (version, mapping) if mapping is not None else None
