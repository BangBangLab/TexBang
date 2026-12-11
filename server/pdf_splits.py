"""Document-local PDF export settings, verified build snapshots, and immutable downloads."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from nexttex import pdf_parts
from nexttex.atomic import write_atomically
from nexttex.compile import MACHINE_BUILDS, ProjectPaths
from nexttex.deps import DependencyGraph
from nexttex.paths import state_home
from nexttex.project import ignored_directory, is_ours

HEX = re.compile(r"[0-9a-f]{64}\Z")
GUARD = threading.RLock()
PINS = Counter()
WORKERS = [threading.Lock() for _ in range(32)]
MAX_EXPORTS = 8


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def store_path(project_id: str) -> Path:
    return state_home() / "pdf-splits" / digest(project_id.encode())


def cleanup_store(project_id: str) -> None:
    """Remove all cached PDF-split snapshots and exports for a deleted project."""
    shutil.rmtree(store_path(project_id), ignore_errors=True)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, encoded(data))


def stamp(p):
    try:
        info = p.stat()
        if stat.S_ISREG(info.st_mode):
            return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except OSError:
        pass
    return None


def dir_clock(directory):
    try:
        record = directory.stat()
        if stat.S_ISDIR(record.st_mode):
            return [record.st_dev, record.st_ino, record.st_mtime_ns, record.st_ctime_ns]
    except OSError:
        pass
    return None


def names_in(project, directory):
    """One level of the paper. The compiler and OmniTex create files outside this set."""
    names, children, files = [], [], []
    with os.scandir(directory) as entries:
        for entry in entries:
            p = Path(entry.path)
            if is_ours(entry.name):
                continue
            if entry.is_symlink():
                # A file can be retargeted between existing inputs without
                # changing either target. Record the link text without opening
                # its destination, which can be a directory outside the paper.
                target_hash = digest(os.fsencode(os.readlink(p)))
                names.append("l:" + entry.name + ":" + target_hash)
            elif entry.is_dir(follow_symlinks=False):
                if entry.name == ".omnitex" or p == project.build_dir or ignored_directory(p):
                    continue
                children.append(p)
                names.append("d:" + entry.name)
            elif entry.is_file(follow_symlinks=False):
                files.append(p)
                names.append("f:" + entry.name)
    return digest(encoded(sorted(names))), children, files


def stat_inputs(project):
    """Only before a whole engine pass. TeX can conditionally load a previously absent file."""
    entries, directories = {}, {}
    pending = [project.root]
    while pending:
        directory = pending.pop()
        tick = dir_clock(directory)
        signature, children, files = names_in(project, directory)
        if tick is None or dir_clock(directory) != tick:
            return None
        directories[directory.relative_to(project.root).as_posix()] = [tick, signature]
        pending.extend(children)
        for file in files:
            recorded = stamp(file)
            if recorded is not None:
                entries[file.relative_to(project.root).as_posix()] = recorded
    return {"files": entries, "directories": directories}


def inputs_of(project, paths, before):
    """The recorder names files TeX actually read, including nested, implicitly loaded inputs."""
    root = project.root.resolve()
    document = paths.main.relative_to(project.root).as_posix()
    actual = {document: document}
    fls = paths.build_dir / (paths.jobname + ".fls")
    if fls.is_file():
        rows = fls.read_text(encoding="utf-8", errors="replace").splitlines()
        base = paths.workdir
        outputs = {(paths.workdir / row[7:].strip('"')).resolve() for row in rows if row.startswith("OUTPUT ")}
        for row in rows:
            if row.startswith("PWD "):
                proposed = Path(row[4:])
                if proposed.is_absolute():
                    base = proposed
            elif row.startswith("INPUT "):
                file = Path(row[6:].strip('"'))
                try:
                    resolved = (base / file).resolve()
                    local = resolved.relative_to(root).as_posix()
                except (OSError, ValueError, RuntimeError):
                    continue
                if local in before:
                    actual[local] = local
                    # The marker parser follows the literal name in \input. A
                    # symlink under the project may denote this same recorded
                    # file; keep both spellings without reading outside root.
                    logical = Path(os.path.abspath(base / file))
                    if logical.is_relative_to(root):
                        actual[logical.relative_to(root).as_posix()] = local
                elif (resolved not in outputs and not resolved.is_relative_to(paths.build_dir.resolve())
                      and resolved.is_file() and not is_ours(resolved.name)
                      and not any(part.startswith(".") for part in Path(local).parts)):
                    # An input was created while TeX was running; its original
                    # bytes cannot be paired with this PDF with certainty.
                    return actual, None
    # Bibliography files biber reads are not necessarily in the engine's .fls.
    graph = DependencyGraph(project.root)
    reachable = graph.reachable([document])
    references = set(actual.values()) | {n for n in reachable if Path(n).suffix.lower() == ".bib"}
    if not fls.is_file():
        references.update(reachable)
    values = {n: before[n] for n in sorted(references) if n in before}
    for option in ("nexttex.toml", ".latexmkrc", "latexmkrc"):
        values[option] = before.get(option)
    return actual, values


def aux_text(paths):
    root = paths.build_dir.resolve()
    pending, seen, chunks = [root / (paths.jobname + ".aux")], set(), []
    while pending:
        p = pending.pop()
        if p in seen or not p.is_relative_to(root) or not p.is_file() or p.is_symlink():
            continue
        seen.add(p)
        data = p.read_text(encoding="utf-8", errors="replace")
        chunks.append(data)
        for rel in re.findall(r"\\@input\{([^{}]+\.aux)\}", data):
            child = (root / rel).resolve()
            if child.is_relative_to(root):
                pending.append(child)
    return "\n".join(chunks)


def copy_digest(source, target):
    value = hashlib.sha256()
    with source.open("rb") as inp, target.open("wb") as out:
        for chunk in iter(lambda: inp.read(256 * 1024), b""):
            out.write(chunk)
            value.update(chunk)
    return value.hexdigest()


def current_inputs(project, values, directories):
    # Existing input contents are tracked individually; new/shadowing inputs
    # change their parent directory. Re-list only a changed directory, never
    # every paper file on a read of the settings or the download list.
    for relative, (tick, signature) in directories.items():
        directory = project.root / relative
        if dir_clock(directory) != tick:
            try:
                if names_in(project, directory)[0] != signature:
                    return False
            except OSError:
                return False
    root = project.root.resolve()
    for name, recorded in values.items():
        file = project.root / name
        try:
            if file.resolve() != root / name or stamp(file) != recorded:
                return False
        except (OSError, RuntimeError):
            return False
    return True


def expired():
    return pdf_parts.SplitError("expired", "This PDF export has expired. Refresh the download list.", 410)


def choice_anchors(rules):
    anchors = {}
    for cut in rules["cuts"]:
        if cut["kind"] == "page":
            continue
        marker = cut.get("marker")
        if marker == "/appendix":
            marker = r"\appendix"
        anchors[cut["id"]] = [cut["kind"], marker]
    return anchors


def legacy_rule_key(rules):
    return digest(encoded([pdf_parts.legacy_cut(cut) for cut in rules["cuts"]]))


def snapshot_choices(record, rules):
    choices = record.get("choices", {})
    if "anchors" not in record:
        return choices if record.get("rules") == legacy_rule_key(rules) else {}
    anchors = choice_anchors(rules)
    result = {}
    for field in ("occurrences", "sharedPages"):
        kept = {key: answer for key, answer in choices.get(field, {}).items()
                if key in anchors and record["anchors"].get(key) == anchors[key]}
        if kept:
            result[field] = kept
    if "lastBodyPage" in choices:
        result["lastBodyPage"] = choices["lastBodyPage"]
    return result


class PdfSplits:
    def __init__(self, project):
        self.project = project
        self.root = store_path(project.id)
        self.requested = set()
        self.proofs = {}
        self.jobs = {}

    def create_store(self):
        self.root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.mkdir(exist_ok=True, mode=0o700)

    def directory(self, document):
        return self.root / "documents" / digest(document.encode())

    def config(self, document):
        stored = read(self.directory(document)/"settings.json", {"revision": 0, "settings": {}})
        return {"revision": stored["revision"], "settings": pdf_parts.settings(stored["settings"])}

    def update(self, document, revision, value, table=False):
        table = table or pdf_parts.table_settings(value)
        with GUARD:
            current = self.config(document)
            self.expect_revision(current, revision)
            canonical = (pdf_parts.settings(value) if table else
                         pdf_parts.merge_legacy(value, current["settings"]))
            if canonical != current["settings"]:
                # The old hash included the complete ordered cut list. Convert
                # while that list is still available, before the first reorder.
                for sid in self.history(document):
                    file = self.directory(document)/"snapshots"/sid/"choices.json"
                    record = read(file, {})
                    old = current["settings"]
                    if "anchors" not in record and record.get("rules") == legacy_rule_key(old):
                        save(file, {"anchors": choice_anchors(old), "choices": snapshot_choices(record, old)})
                self.create_store()
                current = {"revision": revision + 1, "settings": canonical}
                save(self.directory(document)/"settings.json", current)
        return self.state(document, table)

    @staticmethod
    def expect_revision(config, revision):
        if type(revision) is not int or config["revision"] != revision:
            raise pdf_parts.SplitError("settings_changed", "The settings were changed. Reload before editing.", 409)

    def state(self, document, table=True):
        with GUARD:
            cfg = self.config(document)
            directory = self.directory(document)
            export_id = read(directory/"latest.json")
            latest = read(self.root/"exports"/export_id/"manifest.json") if export_id else None
            info = self.snapshot_info(document, latest["snapshotId"]) if latest else None
        if not table:
            cfg["settings"] = pdf_parts.legacy_settings(cfg["settings"])
        stale = not info or not current_inputs(self.project, info["inputs"], info["directories"])
        if latest:
            latest["stale"] = stale
        return {"document": document, **cfg, "latest": latest, "stale": bool(stale)}

    def snapshot_info(self, document, snapshot):
        if not snapshot or not isinstance(snapshot, str) or not HEX.fullmatch(snapshot):
            return None
        return read(self.directory(document)/"snapshots"/snapshot/"info.json")

    def history(self, document):
        return read(self.directory(document)/"snapshots.json", [])

    def before(self, paths, main_source=None):
        stamps = stat_inputs(self.project)
        if main_source is not None and paths.main.read_text(encoding="utf-8", errors="replace") != main_source:
            return None
        return stamps

    def capture(self, paths, before):
        document = paths.main.relative_to(self.project.root).as_posix()
        if before is None or document not in before["files"]:
            return
        files, dirs = before["files"], before["directories"]
        actual, inputs = inputs_of(self.project, paths, files)
        if inputs is None or not current_inputs(self.project, inputs, dirs):
            return
        proof = (actual, inputs, dirs, aux_text(paths), stamp(paths.pdf), stamp(paths.synctex), time.time())
        if document not in self.requested and not (self.directory(document)/"settings.json").is_file():
            # Ordinary documents do not get permanent private copies. A first
            # export can still use an ordinary full build that has not since
            # been overwritten. Retain only recorder evidence, not the PDF.
            self.proofs.pop(document, None)
            self.proofs[document] = proof
            if len(self.proofs) > 32:
                self.proofs.pop(next(iter(self.proofs)))
            return
        self._publish(paths, proof)

    def promote(self, paths):
        document = paths.main.relative_to(self.project.root).as_posix()
        proof = self.proofs.pop(document, None)
        if proof:
            self._publish(paths, proof)

    def _publish(self, paths, proof):
        document = paths.main.relative_to(self.project.root).as_posix()
        actual, inputs, dirs, aux, pdf_stamp, map_stamp, built_at = proof
        if (not pdf_stamp or stamp(paths.pdf) != pdf_stamp or stamp(paths.synctex) != map_stamp
                or not current_inputs(self.project, inputs, dirs)):
            return
        directory = self.directory(document)
        snapshots = directory / "snapshots"
        self.create_store()
        snapshots.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="capture-", dir=directory) as temp:
            work = Path(temp) / "snapshot"
            work.mkdir()
            pdf_hash = copy_digest(paths.pdf, work/"paper.pdf")
            with (work/"paper.pdf").open("rb") as stream:
                stream.seek(max(0, stream.seek(0, 2) - 1024))
                if not stream.read().rstrip().endswith(b"%%EOF"):
                    return
            map_hash = copy_digest(paths.synctex, work/"paper.synctex.gz") if paths.synctex.is_file() else ""
            sources = {name: (self.project.root/actual[name]).read_text(encoding="utf-8", errors="replace")
                       for name in sorted(actual) if Path(name).suffix.lower() in ("", ".tex", ".ltx")}
            if (stamp(paths.pdf) != pdf_stamp or stamp(paths.synctex) != map_stamp
                    or not current_inputs(self.project, inputs, dirs)):
                return
            save(work/"sources.json", sources)
            (work/"aux.txt").write_text(aux, encoding="utf-8")
            membership = {name: entry[1] for name, entry in dirs.items()}
            sid = digest(encoded([document, pdf_hash, map_hash, digest(encoded(sources)), digest(aux.encode()), inputs, membership]))
            save(work/"info.json", {"document": document, "snapshotId": sid, "builtAt": built_at, "inputs": inputs, "directories": dirs})
            with GUARD:
                target = snapshots/sid
                if not target.exists():
                    work.replace(target)
                history = [sid] + [i for i in self.history(document) if i != sid]
                save(directory/"snapshots.json", history[:2])
                self._prune(document)

    def _prune(self, document):
        """Run under GUARD. Open responses or in-progress workers keep their inputs until release."""
        directory = self.directory(document)
        keep = self.history(document)
        entries = read(directory/"exports.json", [])
        retained = []
        for ident in entries:
            path = self.root/"exports"/ident
            meta = read(path/"manifest.json")
            if meta and meta["snapshotId"] in keep and len(retained) < MAX_EXPORTS:
                retained.append(ident)
            elif PINS[path]:
                retained.append(ident)
            else:
                shutil.rmtree(path, ignore_errors=True)
        if entries != retained:
            save(directory/"exports.json", retained)
        snapshots = directory/"snapshots"
        if snapshots.is_dir():
            for path in snapshots.iterdir():
                if path.name not in keep and not PINS[path]:
                    shutil.rmtree(path, ignore_errors=True)

    @contextmanager
    def pin(self, document, path):
        with GUARD:
            if not path.is_dir():
                raise expired()
            PINS[path] += 1
        try:
            yield path
        finally:
            with GUARD:
                PINS[path] -= 1
                if not PINS[path]:
                    del PINS[path]
                self._prune(document)

    async def ensure(self, session, document):
        self.requested.add(document)
        session.collab.flush()
        running = self.jobs.get(document)
        if running is None or running.done():
            running = asyncio.create_task(self._ensure(session, document))
            self.jobs[document] = running
        try:
            return await asyncio.shield(running)
        finally:
            if running.done() and self.jobs.get(document) is running:
                self.jobs.pop(document, None)

    def fresh(self, document):
        ids = self.history(document)
        info = self.snapshot_info(document, ids[0]) if ids else None
        return bool(info and current_inputs(self.project, info["inputs"], info["directories"]))

    async def _ensure(self, session, document):
        # Normal builds and all exports share this queue. A build already in flight
        # can publish a usable snapshot while this request waits its turn.
        async with session.queue.slot(), MACHINE_BUILDS.slot():
            if await asyncio.to_thread(self.fresh, document):
                return self.history(document)[0]
            state = session.documents.get(document)
            scheduler = state.compiler if state else None
            if scheduler is None:
                paths = ProjectPaths(root=self.project.root, main=self.project.root/document, build_dir=self.project.build_dir)
                if any(other.paths.jobname == paths.jobname for other in session.documents.values()):
                    raise pdf_parts.SplitError("document_collision", "Two documents share the same PDF job name.", 409)
                scheduler = session.scheduler_for(paths)
            try:
                await asyncio.to_thread(self.promote, scheduler.paths)
                if await asyncio.to_thread(self.fresh, document):
                    return self.history(document)[0]
                scheduler.rediscover_inputs()
                result = await scheduler.build(force_full=True)
            finally:
                if state is None:
                    scheduler.cleanup()
            if await asyncio.to_thread(self.fresh, document):
                return self.history(document)[0]
            old = self.history(document)
            errors = result.log.errors if result.log else []
            message = errors[0].message if errors else "A complete, successful PDF of this source version is unavailable."
            raise pdf_parts.SplitError("compile_failed", message, previousSnapshotId=old[0] if old else None)

    def manifest(self, document, revision, sid, raw_choices):
        from nexttex.pdf_markers import analyze
        from pypdf.errors import PyPdfError

        with GUARD:
            config = self.config(document)
            self.expect_revision(config, revision)
            if not isinstance(sid, str) or not HEX.fullmatch(sid) or sid not in self.history(document):
                raise expired()
            rules = config["settings"]
            supplied = pdf_parts.decisions(raw_choices, rules)
            directory = self.directory(document)
            snapshot = directory/"snapshots"/sid
        decisions_file = snapshot/"choices.json"

        def saved_choices():
            return snapshot_choices(read(decisions_file, {}), rules)

        def combined(previous):
            current = dict(previous)
            sides = dict(previous.get("sharedPages", {}))
            for key, occurrence in supplied.get("occurrences", {}).items():
                if previous.get("occurrences", {}).get(key) != occurrence:
                    sides.pop(key, None)
            if sides:
                current["sharedPages"] = sides
            else:
                current.pop("sharedPages", None)
            for field, value in supplied.items():
                if isinstance(value, dict):
                    current[field] = {**current.get(field, {}), **value}
                else:
                    current[field] = value
            return current

        with self.pin(document, snapshot):
            info = read(snapshot/"info.json")
            analysis = None
            # Layout extraction can be slow, so do it outside the lock. If
            # another tab confirms a different cut during it, reapply our
            # answers to the new set without rerunning TeX or rereading layout.
            for _ in range(16):
                with GUARD:
                    previous = saved_choices()
                choices = combined(previous)
                eid = digest(encoded([document, sid, revision, rules, choices, 2]))
                export = self.root/"exports"/eid
                cached = read(export/"manifest.json")
                if not cached:
                    try:
                        if analysis is None:
                            mapping = snapshot/"paper.synctex.gz"
                            analysis = analyze(snapshot/"paper.pdf", document, read(snapshot/"sources.json"),
                                               project_root=self.project.root, synctex=mapping if mapping.is_file() else None,
                                               aux=(snapshot/"aux.txt").read_text(encoding="utf-8"), shadow=None)
                        parts, issues, body, rows = pdf_parts.table_plan(analysis, document, rules, choices)
                    except PyPdfError as error:
                        raise pdf_parts.SplitError("unreadable_pdf", "The complete PDF could not be read.") from error
                    base = f"/api/projects/{self.project.id}/pdf-splits/{eid}"
                    for part in parts:
                        part["url"] = f"{base}/parts/{part['id']}.pdf"
                    cached = {"document": document, "revision": revision, "snapshotId": sid, "exportId": eid,
                              "builtAt": info["builtAt"], "totalPages": body["total"], "fullUrl": base + "/full.pdf",
                              "zipUrl": base + "/all.zip" if parts else None, "parts": parts, "issues": issues,
                              "body": body, "rows": rows}
                if "lastBodyPage" in supplied and any(pdf_parts.in_document(c, cached["totalPages"]) for c in rules["cuts"]):
                    raise pdf_parts.SplitError("invalid_choice", "Confirm an automatic body end only when there are no split boundaries.")
                with GUARD:
                    self.expect_revision(self.config(document), revision)
                    if sid not in self.history(document):
                        raise expired()
                    newer = saved_choices()
                    if previous != newer:
                        for key in supplied.get("sharedPages", {}):
                            was = previous.get("occurrences", {}).get(key)
                            now = newer.get("occurrences", {}).get(key)
                            if was != now and supplied.get("occurrences", {}).get(key) != now:
                                raise pdf_parts.SplitError("choices_changed", "Another tab selected a different occurrence. Reload it.", 409)
                        for field, value in supplied.items():
                            if isinstance(value, dict):
                                for cut, answer in value.items():
                                    was, now = previous.get(field, {}).get(cut), newer.get(field, {}).get(cut)
                                    if was != now and now != answer:
                                        raise pdf_parts.SplitError("choices_changed", "Another tab confirmed this cut. Reload it.", 409)
                            elif previous.get(field) != newer.get(field) and newer.get(field) != value:
                                raise pdf_parts.SplitError("choices_changed", "Another tab confirmed this page. Reload it.", 409)
                        continue
                    if supplied and previous != choices:
                        save(decisions_file, {"anchors": choice_anchors(rules), "choices": choices})
                    save(export/"manifest.json", cached)
                    entries = read(directory/"exports.json", [])
                    save(directory/"exports.json", [eid] + [i for i in entries if i != eid])
                    if self.history(document)[0] == sid:
                        save(directory/"latest.json", eid)
                    self._prune(document)
                return {**cached, "stale": not current_inputs(self.project, info["inputs"], info["directories"])}
            raise pdf_parts.SplitError("choices_changed", "The page confirmations are changing. Reload and try again.", 409)

    @contextmanager
    def asset(self, eid, asset):
        if not HEX.fullmatch(eid):
            raise expired()
        export = self.root/"exports"/eid
        with GUARD:
            manifest = read(export/"manifest.json")
            if not manifest:
                raise expired()
            document = manifest["document"]
            snapshot = self.directory(document)/"snapshots"/manifest["snapshotId"]
            if not snapshot.is_dir() or manifest["snapshotId"] not in self.history(document):
                raise expired()
        with self.pin(document, export), self.pin(document, snapshot):
            pdf = snapshot/"paper.pdf"
            if asset == "full.pdf":
                yield pdf, pdf_parts.filename(Path(document).stem), "application/pdf", True
                return
            parts = manifest["parts"]
            if not parts:
                raise pdf_parts.SplitError("unresolved", "Confirm the cut boundaries before downloading.", 409)
            selected = next((part for part in parts if asset == "parts/" + part["id"] + ".pdf"), None)
            if not selected and asset != "all.zip":
                raise pdf_parts.SplitError("unknown_part", "Unknown PDF part.", 404)
            with WORKERS[int(eid[:8], 16) % len(WORKERS)]:
                def materialize(part):
                    if part["from"] == 1 and part["to"] == manifest["totalPages"]:
                        return pdf
                    dest = export / (part["id"] + ".pdf")
                    if not dest.is_file():
                        from pypdf.errors import PyPdfError

                        with tempfile.TemporaryDirectory(dir=export, prefix="part-") as tmp:
                            local = Path(tmp)/"part.pdf"
                            try:
                                pdf_parts.write_part(pdf, local, part["from"], part["to"])
                            except PyPdfError as error:
                                raise pdf_parts.SplitError(
                                    "unreadable_pdf",
                                    "The complete PDF could not be read.",
                                ) from error
                            local.replace(dest)
                    return dest
                if selected:
                    file = materialize(selected)
                    response = file, selected["name"], "application/pdf", False
                else:
                    file = export/"all.zip"
                    if not file.is_file():
                        with tempfile.TemporaryDirectory(dir=export, prefix="zip-") as tmp:
                            local = Path(tmp)/"parts.zip"
                            with zipfile.ZipFile(local, "w", compression=zipfile.ZIP_STORED) as archive:
                                for part in parts:
                                    archive.write(materialize(part), part["name"])
                            local.replace(file)
                    response = file, Path(document).stem + ".zip", "application/zip", False
            yield response
