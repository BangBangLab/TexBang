"""Expanded, paste-ready title and abstract from a single TeX document."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import quote, urlsplit

from . import deps, webbuild
from .project import Project, kind_of_file
from .sandbox import SandboxUnavailableError, wrap_command

Field = Literal["title", "abstract"]
_LTX = "{http://dlmf.nist.gov/LaTeXML}"
_MATHML = "{http://www.w3.org/1998/Math/MathML}"
_TIMEOUT = 30
_slots = threading.BoundedSemaphore(2)
_BLOCKS = {"p", "para", "block", "quote", "quotation", "equation", "equationgroup", "itemize", "enumerate"}
_DECORATION = {"tag", "tags", "toctitle"}
_UNSUPPORTED = {"graphics", "picture", "figure", "table", "tabular"}
_MACRO_DEFINITION = re.compile(
    r"\\(?:def|gdef|edef|xdef|let|(?:new|renew|provide)command|"
    r"DeclareRobustCommand|(?:New|Renew|Provide|Declare)(?:Expandable)?DocumentCommand|"
    r"DeclareMathOperator)(?![A-Za-z@])"
)
_MATH_DOLLAR = re.compile(r"(?<!\\)((?:\\\\)*)\\(?:mathdollar|char[ \t]*36[ \t]*\\relax)(?![A-Za-z@])[ \t]*")
_MISSING_INPUT = re.compile(r"^Error:missing_file:.*? Can't find TeX file (.+)$")


class Formula(TypedDict):
    tex: str
    display: bool


class CopyText(TypedDict):
    text: str | None
    formulas: list[Formula]


class ConversionError(ValueError):
    """The selected field could not be converted faithfully."""


class ConverterUnavailable(ConversionError):
    """The managed conversion runtime cannot take this request."""


def _snapshot(project: Project, destination: Path, live: dict[str, str]) -> None:
    # Keep paths, so the converter finds the same inputs and local packages.
    resolved_root = project.root.resolve()
    for relative in webbuild._manifest(project):
        source = project.resolve(relative.as_posix())
        if source.is_symlink():
            continue
        try:
            source.resolve().relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if kind_of_file(source) != "text":
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        changed = live.get(relative.as_posix())
        if changed is None:
            shutil.copyfile(source, target)
        else:
            target.write_text(changed, encoding="utf-8")


def _convert(executable: Path, snapshot: Path, main: Path) -> ET.Element:
    xml = snapshot.parent / "submission.xml"
    log = snapshot.parent / "conversion.log"
    command = [
        str(executable), "--format=xml", "--post", "--pmml", "--unicodemath", "--keep-xmath",
        "--nobibtex", "--nographicimages", "--nocache", "--nocomments",
        f"--timeout={_TIMEOUT - 5}", f"--path={main.parent}", f"--path={snapshot}",
        f"--path={webbuild.BINDINGS}", f"--source={main.name}", f"--dest={xml}", f"--log={log}",
    ]
    conv_env = webbuild.converter_environment()
    ro_paths: list[Path] = [webbuild.BINDINGS, executable.parent]
    fmt_cache = conv_env.get("LATEXML_FORMAT_CACHE")
    if fmt_cache:
        cache_path = Path(fmt_cache)
        if cache_path.exists():
            ro_paths.append(cache_path)
    try:
        run_cmd, run_env = wrap_command(
            command,
            rw_paths=[snapshot.parent],
            ro_paths=ro_paths,
            workdir=main.parent,
            env=conv_env,
            allow_network=False,
        )
    except SandboxUnavailableError as error:
        raise ConverterUnavailable(str(error)) from error
    try:
        done = subprocess.run(
            run_cmd, cwd=main.parent, env=run_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        raise ConversionError("LaTeXML timed out while preparing submission text. Try again.") from error
    except OSError as error:
        raise ConverterUnavailable("OmniTex could not start the LaTeXML converter.") from error
    if done.returncode or not xml.is_file():
        raise ConversionError("LaTeXML could not read the document. Check its class and included source files.")
    try:
        # A missing input can leave a partial paragraph without an error node.
        if log.is_file():
            with log.open(encoding="utf-8", errors="replace") as diagnostics:
                for line in diagnostics:
                    match = _MISSING_INPUT.match(line)
                    if match:
                        raise ConversionError(f"Could not read the TeX input {match[1][:100]}.")
        return ET.parse(xml).getroot()
    except (ET.ParseError, OSError) as error:
        raise ConversionError("LaTeXML did not return a complete document.") from error


def _name(node: ET.Element) -> str:
    return node.tag.removeprefix(_LTX)


def _check_field(node: ET.Element) -> None:
    for child in node.iter():
        name = _name(child)
        styles = set(child.get("class", "").split())
        if name == "ERROR" or child.tag == _MATHML + "merror":
            detail = " ".join("".join(child.itertext()).split())[:100]
            raise ConversionError(f"Could not expand {detail}." if detail else "LaTeX expansion failed in this field.")
        if styles & {"ltx_missing_citation", "ltx_missing_label"}:
            key = (child.get("title") or child.get("labelref") or child.get("idref") or "").removeprefix("LABEL:")
            raise ConversionError(f"Could not resolve the reference {key}." if key else "This field has an unresolved reference.")
        if name in _UNSUPPORTED:
            raise ConversionError(f"Submission text cannot include a {name}.")


def _title(node: ET.Element) -> str:
    name = _name(node)
    if name in _DECORATION or name == "note":
        return ""
    if name in {"break", "linebreak"}:
        return " "
    if name == "Math":
        annotation = node.find(f".//{_MATHML}annotation[@encoding='application/x-unicodemath']")
        if annotation is not None and annotation.text:
            return annotation.text
        if node.get("text"):
            return node.attrib["text"]
        raise ConversionError("Could not convert a title formula to plain text.")
    return (node.text or "") + "".join(_title(child) + (child.tail or "") for child in node)


def _escape(text: str | None) -> str:
    text = re.sub(r"[ \t\r\n]+", " ", text or "")
    return re.sub(r"([\\`*_\[\]<>$~])", r"\\\1", text)


def _wrap(text: str, marker: str) -> str:
    inside = text.strip()
    if not inside:
        return text
    return text[:len(text) - len(text.lstrip())] + marker + inside + marker + text[len(text.rstrip()):]


def _inline_code(text: str) -> str:
    fence = "`" * (1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    pad = " " if text.startswith(("`", " ")) or text.endswith(("`", " ")) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _math_tex(node: ET.Element) -> str:
    tex = node.get("tex", "").strip()
    if not tex:
        raise ConversionError("LaTeXML did not return expanded TeX for a formula.")
    definition = _MACRO_DEFINITION.search(tex)
    if definition:
        raise ConversionError(f"A formula still contains the macro definition {definition[0]}.")
    # Oxide emits either mathdollar or character 36. The control symbol
    # also keeps the literal dollar escaped inside Markdown math delimiters.
    return _MATH_DOLLAR.sub(r"\1\\$", tex)


def _equation_row(node: ET.Element) -> tuple[str, bool]:
    fork = node.find(_LTX + "MathFork")
    if fork is not None:
        cells = fork.findall(f"{_LTX}MathBranch//{_LTX}td")
        if len(cells) > 1:
            return " & ".join(" ".join(_math_tex(math) for math in cell.findall(_LTX + "Math")) for cell in cells), True
        node = fork
    math = node.find(_LTX + "Math")
    if math is None:
        raise ConversionError("Could not read a displayed equation in the abstract.")
    return _math_tex(math), False


class _Markdown:
    def __init__(self) -> None:
        self.formulas: list[Formula] = []

    def math(self, tex: str, display: bool) -> str:
        self.formulas.append({"tex": tex, "display": display})
        return f"$$\n{tex}\n$$" if display else f"${tex}$"

    def inline(self, node: ET.Element) -> str:
        name = _name(node)
        if name in _DECORATION:
            return ""
        if name in {"break", "linebreak"}:
            return "  \n"
        if name == "Math":
            return self.math(_math_tex(node), display=False)
        fonts = node.get("font", "").split()
        href = node.get("href", "") if name == "ref" else ""
        if ("typewriter" in fonts and not href) or name == "verbatim":
            return _inline_code(re.sub(r"\s+", " ", "".join(node.itertext())))

        text = _escape(node.text) + "".join(self.inline(child) + _escape(child.tail) for child in node)
        if href:
            try:
                external = urlsplit(href).scheme.lower() in {"https", "http", "mailto"}
            except ValueError:
                external = False
            if external:
                target = quote(href, safe=":/?#[]@!$&'()*+,;=%")
                return f"[{text.strip()}](<{target}>)"
        if name == "emph" or "italic" in fonts or "slanted" in fonts:
            text = _wrap(text, "*")
        if "bold" in fonts or name == "title":
            text = _wrap(text, "**")
        return text

    def block(self, node: ET.Element) -> str:
        name = _name(node)
        if name == "Math":
            return self.math(_math_tex(node), display=True)
        if name in {"equation", "equationgroup"}:
            equations = [node] if name == "equation" else node.findall(f".//{_LTX}equation")
            if not equations:
                raise ConversionError("Could not read a displayed equation in the abstract.")
            rows = [_equation_row(equation) for equation in equations]
            aligned = any(alignment for _, alignment in rows)
            body = " \\\\\n".join(tex for tex, _ in rows)
            if aligned or len(rows) > 1:
                env = "aligned" if aligned else "gathered"
                body = f"\\begin{{{env}}}\n{body}\n\\end{{{env}}}"
            return self.math(body, display=True)
        if name in {"itemize", "enumerate"}:
            items = []
            for index, item in enumerate(node.findall(_LTX + "item"), start=1):
                lead = f"{index}. " if name == "enumerate" else "- "
                first, *lines = self.paragraphs(item).splitlines() or [""]
                items.append("\n".join([lead + first, *(" " * len(lead) + line for line in lines)]))
            return "\n".join(items)
        body = self.paragraphs(node)
        if name in {"quote", "quotation"}:
            return "\n".join(f"> {line}" if line else ">" for line in body.splitlines())
        return body

    def paragraphs(self, node: ET.Element) -> str:
        parts: list[str] = []
        inline = [_escape(node.text)]
        for child in node:
            name = _name(child)
            if name in _BLOCKS or (name == "Math" and child.get("mode") == "display"):
                parts.append(self.paragraph(inline))
                parts.append(self.block(child))
                inline.clear()
            else:
                inline.append(self.inline(child))
            inline.append(_escape(child.tail))
        parts.append(self.paragraph(inline))
        return "\n\n".join(part for part in parts if part)

    @staticmethod
    def paragraph(inline: list[str]) -> str:
        text = "".join(inline).strip()
        text = re.sub(r"^(#+|[-+])(?= )", r"\\\1", text)
        return re.sub(r"^(\d+)([.)])(?= )", r"\1\\\2", text)


def _render(xml: ET.Element, field: Field) -> CopyText:
    node = xml.find(_LTX + field)
    if node is None:
        return {"text": None, "formulas": []}
    _check_field(node)
    if field == "title":
        return {"text": " ".join(_title(node).split()) or None, "formulas": []}
    markdown = _Markdown()
    return {"text": markdown.paragraphs(node) or None, "formulas": markdown.formulas}


def extract(project: Project, document: str, field: Field, live: dict[str, str]) -> CopyText:
    executable = webbuild.converter_binary()
    if not executable.is_file():
        raise ConverterUnavailable("The OmniTex LaTeXML runtime is unavailable.")
    if not _slots.acquire(blocking=False):
        raise ConverterUnavailable("The submission text converter is busy. Try again.")
    try:
        with tempfile.TemporaryDirectory(prefix="omnitex-submission-") as directory:
            snapshot = Path(directory) / "source"
            try:
                _snapshot(project, snapshot, live)
                main = snapshot / document
                source = main.read_text(encoding="utf-8")
            except (OSError, ValueError) as error:
                raise ConversionError("Could not read the selected TeX document and its inputs. Try again.") from error
            if not deps.is_standalone(source):
                raise ConversionError("The selected TeX file is not a standalone document.")
            return _render(_convert(executable, snapshot, main), field)
    finally:
        _slots.release()
