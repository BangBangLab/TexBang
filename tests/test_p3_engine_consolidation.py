"""Regression tests for Milestone 5 (P3) engine parser and utility consolidation."""

from __future__ import annotations

import gzip
from pathlib import Path
from unittest import mock

import pytest

from nexttex import (
    bibcheck,
    bibfix,
    bibtex,
    bundle,
    compile as tex_compile,
    deps,
    export,
    gitrepo,
    http_identity,
    page_parts,
    pages,
    paperhtml,
    paperpdfs,
    passes,
    published,
    synctex,
    texpkg,
    texscan,
    tools,
    version,
    webdiagrams,
    webthesis,
    webworker,
)
from nexttex.highlights import layout as hl_layout
from nexttex.references import _load


def test_texscan_comment_balanced_group_and_escaped_backslash():
    # Double backslash before `}` closes the group rather than escaping `}`.
    text = r"\section{End with line break\\} trailing"
    brace_at = text.index("{")
    assert texscan.group_end(text, brace_at) == text.index("}") + 1
    assert texscan.balanced_group(text, brace_at) == r"End with line break\\"

    # Escaped percent is not a comment; double backslash before percent IS a comment.
    assert texscan.comment_start(r"50\% valid % actual") == 11
    assert texscan.comment_start(r"line\\ % comment") == 7
    assert texscan.strip_comments_bytes(b"50\\% kept % drop\nnext\n") == b"50\\% kept \nnext\n"


def test_webthesis_strip_comments_preserves_escaped_percent(tmp_path: Path):
    cls = tmp_path / "XJTU-thesis.cls"
    cls.write_bytes(b"\\renewcommand{\\title}[2]{}\n\\renewcommand{\\author}[2]{}\n")
    main = tmp_path / "main.tex"
    main.write_bytes(
        b"% \\documentclass{XJTU-thesis}\n"
        b"% 95\\% comment\n"
        b"\\documentclass{XJTU-thesis} % 95\\% note\n"
        b"\\title{A}{B}\n\\begin{document}\nHi\n\\end{document}\n"
    )
    digests: dict[Path, bytes] = {}
    with webthesis.prepare(main, tmp_path, digests) as active:
        assert active is True
        assert b"\\nxttl{A}{B}" in main.read_bytes()
    assert b"\\title{A}{B}" in main.read_bytes()


def test_highlights_layout_recognizes_tabular_star_array_and_longtable():
    assert "tabular*" in hl_layout.TABLE_ENVS
    assert "array" in hl_layout.TABLE_ENVS
    assert "longtable" in hl_layout.TABLE_ENVS
    assert "sidewaystable" in hl_layout.FLOAT_TABLE_ENVS
    assert "subtable" in hl_layout.FLOAT_TABLE_ENVS


def test_synctex_iter_raw_records_handles_offsets_equals_magnification_and_plain(tmp_path: Path):
    stream = "\n".join([
        "SyncTeX Version:1",
        "Input:1:main.tex",
        "Output:pdf",
        "Magnification:2000",
        "Unit:1",
        "X Offset:65536",
        "Y Offset:131072",
        "{1",
        "(1,10:65536,65536:65536,65536,0",
        "x1,11:65536,=",
        "}1",
    ]) + "\n"
    plain = tmp_path / "doc.synctex"
    plain.write_text(stream, encoding="utf-8")
    gz = tmp_path / "doc.synctex.gz"
    gz.write_bytes(gzip.compress(stream.encode("utf-8")))

    for path in (plain, gz):
        records = list(synctex.iter_raw_records(path, workdir=tmp_path))
        assert len(records) == 2
        first, second = records
        assert first.page == 1 and first.line == 10 and first.path.name == "main.tex"
        # Unit=1, Mag=2000; SyncTeX converts TeX scaled points to PDF big points (72/72.27).
        bp_per_pt = 72.0 / 72.27
        assert first.x == pytest.approx(3.0 * bp_per_pt)
        assert first.y == pytest.approx(4.0 * bp_per_pt)
        assert second.line == 11
        # `=` reuses previous y baseline.
        assert second.y == pytest.approx(4.0 * bp_per_pt)


def test_deps_and_bundle_graphicspath_whitespace_and_svg(tmp_path: Path):
    (tmp_path / "figs").mkdir()
    (tmp_path / "figs" / "diagram.svg").write_text("<svg/>", encoding="utf-8")
    tex = "\\graphicspath{ {figs/} }\n\\includegraphics{diagram}\n% \\graphicspath{{ignored/}}\n"
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")

    assert deps.graphics_dirs_from_text(tex) == ["figs/"]
    assert export.graphics_dirs([tmp_path / "main.tex"]) == ["figs/"]
    chosen = bundle.files(tmp_path, "main.tex", set(), {"main.tex": tex})
    assert "figs/diagram.svg" in chosen


def test_needs_xelatex_detects_local_cls_for_webdiagrams_and_webworker(tmp_path: Path):
    (tmp_path / "mythesis.cls").write_text("\\LoadClass{ctexbook}\n", encoding="utf-8")
    source = "\\documentclass{mythesis}\n\\begin{document}\n\\today\n\\end{document}\n"

    assert tex_compile.needs_xelatex(source, tmp_path) is True
    _preamble, engine = webdiagrams._build_standalone_preamble(source, project_root=tmp_path)
    assert engine == "xelatex"

    expanded = webworker._restore_today_macro(source, project_root=tmp_path)
    assert "年" in expanded and "月" in expanded and "日" in expanded


def test_openin_policy_centralized():
    assert tools.openin_policy("bangtex") == "r"
    assert tools.openin_policy("/usr/local/bin/bangtex") == "r"
    assert tools.openin_policy("pdflatex") == "p"
    assert tools.openin_policy("xelatex") == "p"


def test_gitrepo_run_git_raw_injects_safe_config_args_and_validates_urls(tmp_path: Path):
    seen_cmd: list[str] = []

    def fake_run(cmd, **kwargs):
        seen_cmd.extend(cmd)
        return mock.Mock(returncode=0, stdout=b"", stderr=b"")

    with mock.patch("nexttex.gitrepo.subprocess.run", side_effect=fake_run):
        gitrepo.run_git_raw(tmp_path, "show", "HEAD:main.tex")

    assert seen_cmd[0] == "git"
    assert "protocol.file.allow=never" in seen_cmd
    assert "core.symlinks=false" in seen_cmd
    assert "core.fsmonitor=false" in seen_cmd

    with pytest.raises(gitrepo.GitError):
        gitrepo.validate_remote_url("file:///etc/passwd")
    with pytest.raises(gitrepo.GitError):
        gitrepo.validate_remote_url("-oProxyCommand=id")
    assert gitrepo.validate_remote_url("https://github.com/org/repo.git", isolate_host_auth=True) == (
        "https://github.com/org/repo.git"
    )


def test_bibtex_parser_handles_unclosed_quote_and_preserves_latex_letters():
    # Unclosed quote in BibTeX used to crash verify_bib.parse_bib with ValueError.
    broken = '@article{k1,\n  title = "Unclosed title,\n  year = {2024}\n}\n'
    parsed_entries = bibtex.parse_entries(broken)
    assert len(parsed_entries) == 1
    assert parsed_entries[0].key == "k1"
    verify_bib = _load("verify_bib")
    assert len(verify_bib.parse_bib(broken)) == 1

    # \o and \ss must fold to o / ss rather than being stripped as unknown macros.
    assert bibtex.fold_ascii_word(r"S{\o}ren") == "Soren"
    assert bibtex.fold_ascii_word(r"Gau{\ss}") == "Gauss"
    assert bibtex.surname_from_author(r"Gau{\ss}, Carl Friedrich", alpha_only=True) == "Gauss"

    # Normalized DOIs match across all modules.
    raw_doi = "https://dx.doi.org/10.1000/XYZ.123."
    assert bibtex.normalize_doi(raw_doi) == "10.1000/xyz.123"
    assert published.normal(raw_doi) == "10.1000/xyz.123"
    assert paperpdfs.normal_doi(raw_doi) == "10.1000/xyz.123"


def test_bibfix_dedupe_cites_skips_commented_lines():
    tex = "% \\cite{a,a}\nReal \\cite{a,a} and 50\\% \\cite{a,a}\n"
    out = bibfix._dedupe_cites(tex, "a")
    assert out.splitlines()[0] == "% \\cite{a,a}"
    assert out.splitlines()[1] == "Real \\cite{a} and 50\\% \\cite{a}"


def test_http_identity_retry_after_and_pages_script_escaping():
    assert http_identity.parse_retry_after({"Retry-After": "5"}, min_wait=0.5, max_wait=30.0) == 5.0
    assert http_identity.parse_retry_after({"Retry-After": "999"}, min_wait=0.5, max_wait=30.0) == 30.0
    assert http_identity.parse_retry_after({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, min_wait=0.5) == 0.5

    escaped = pages.escape_script_json({"x": "</script><!--\u2028"})
    assert "<" not in escaped
    assert "\u2028" not in escaped
    tags = page_parts.maths_tags({"\\foo": "</script>"})
    assert "</script><" not in tags.split("var macros=")[1].split(";function go")[0]

    assert 'data-theme="dark"' in paperhtml.render("<html><head></head><body>ok</body></html>", "dark")


def test_texpkg_missing_file_and_passes_rerun_and_version_sha(tmp_path: Path):
    assert texpkg.missing_file_in_log("! LaTeX Error: File `ulem.sty' not found.") == "ulem.sty"
    assert passes.RERUN.search("Package rerunfilecheck Warning: File `main.out' has changed.")
    assert passes.RERUN.search("Some pages have been shifted")

    dist = tmp_path / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "BUILD_SHA").write_text("abcdef1234567890\n", encoding="utf-8")
    assert version.read_build_sha(tmp_path) == "abcdef1234567890"


def test_synctex_shadow_shift_and_cross_input_baseline_reuse(tmp_path: Path):
    main = tmp_path / "main.tex"
    main.write_text("\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n", encoding="utf-8")
    shadow = tmp_path / ".nexttex-preview-main.tex"
    shadow.write_text(
        "\\documentclass{article}\n\\includeonly{ch1}\n\\begin{document}\nHello\n\\end{document}\n",
        encoding="utf-8",
    )
    stream = "\n".join([
        "SyncTeX Version:1",
        f"Input:1:{shadow}",
        f"Input:2:{tmp_path / 'ch1.tex'}",
        "Output:pdf",
        "Magnification:1000",
        "Unit:1",
        "X Offset:0",
        "Y Offset:0",
        "{1",
        "(1,4:65536,131072:65536,65536,0",
        "x2,7:65536,=",
        "}1",
    ]) + "\n"
    mapping = tmp_path / "main.synctex"
    mapping.write_text(stream, encoding="utf-8")

    records = list(synctex.iter_raw_records(mapping, workdir=tmp_path, shadow=shadow, main=main))
    assert len(records) == 2
    assert records[0].path == main.resolve()
    assert records[0].line == 3  # shifted back by 1 line from shadow -> main
    assert records[1].path == (tmp_path / "ch1.tex").resolve()
    assert records[1].y == pytest.approx(records[0].y)


def test_bibtex_acronyms_preserve_latex_ligatures_and_parse_escaped_braces_and_quotes():
    # LaTeX commands like \AA{} and \AE{} must NOT be wrapped as acronyms.
    title = r"\AA{}ngstr{\"o}m spectroscopy of \AE{}ther with DFT and NMR"
    protected = bibtex.protect_title_caps(title, acronyms_only=True)
    assert r"\AA{}" in protected
    assert r"\AE{}" in protected
    assert "{DFT}" in protected and "{NMR}" in protected
    assert r"\{AA}" not in protected

    # Escaped braces, quoted values with escaped quotes, commented @article, and nested @book inside note.
    bib = (
        "% @article{commented_out, title = {Ignored}}\n"
        '@article{real1,\n'
        '  title = "A \\"quoted\\" {and \\"nested\\"} study",\n'
        '  note = {Contains \\} and @book{fake, year={1999}}},\n'
        '  year = {2025}\n'
        '}\n'
    )
    parsed = bibtex.parse_entries(bib)
    assert [e.key for e in parsed] == ["real1"]
    fmap = parsed[0].field_map()
    assert fmap["year"] == "2025"
    assert "quoted" in fmap["title"]
    assert "@book{fake" in fmap["note"]


def test_http_identity_download_bounded_closes_stream_and_wraps_midstream_errors():
    import requests

    class FakeResp:
        def __init__(self, status_code=200, chunks=(b"ab", b"cd"), fail_mid=False):
            self.status_code = status_code
            self._chunks = chunks
            self._fail_mid = fail_mid
            self.closed = False

        def iter_content(self, _size):
            for c in self._chunks:
                yield c
            if self._fail_mid:
                raise requests.ConnectionError("reset mid-stream")

        def close(self):
            self.closed = True

    class CustomErr(RuntimeError):
        pass

    r_ok = FakeResp(200, (b"ab", b"cd"))
    with mock.patch("requests.get", return_value=r_ok):
        assert http_identity.download_bounded("https://example.invalid/x", max_bytes=10, error_cls=CustomErr) == b"abcd"
    assert r_ok.closed is True

    r_big = FakeResp(200, (b"1234", b"5678"))
    with mock.patch("requests.get", return_value=r_big):
        with pytest.raises(CustomErr, match="too big"):
            http_identity.download_bounded(
                "https://example.invalid/x", max_bytes=5, error_cls=CustomErr, too_large_message="too big"
            )
    assert r_big.closed is True

    r_404 = FakeResp(404)
    with mock.patch("requests.get", return_value=r_404):
        with pytest.raises(CustomErr, match="missing item"):
            http_identity.download_bounded(
                "https://example.invalid/x", max_bytes=10, error_cls=CustomErr, not_found_message="missing item"
            )
    assert r_404.closed is True

    r_err = FakeResp(200, (b"ok",), fail_mid=True)
    with mock.patch("requests.get", return_value=r_err):
        with pytest.raises(CustomErr, match="could not reach host"):
            http_identity.download_bounded("https://example.invalid/x", max_bytes=10, error_cls=CustomErr)
    assert r_err.closed is True


def test_texscan_group_end_handles_comments_and_nested_braces_in_brackets_and_safepath_dot(tmp_path: Path):
    from nexttex.safepath import safe_subpath

    text_comment = "{hello\n% }\nworld}"
    assert texscan.group_end(text_comment, 0) == len(text_comment)

    text_opt = "[{a ] b}] tail"
    assert texscan.group_end(text_opt, 0) == text_opt.index(" tail")

    assert safe_subpath(tmp_path, ".") is None
    assert safe_subpath(tmp_path, "./") is None

