"""The design document's palette and the stylesheet's, held together.

`docs/design.md` opens by saying that when it and the implementation
disagree, that is a bug in one of them, and to decide which rather than
letting them drift silently.  Its own palette section drifted anyway: a
commit updated the table and missed the prose two paragraphs below, so the
document said the pen was `#74408E` while the stylesheet said `#6F2998`, and
it said so for weeks.  Nothing could have noticed, which is why this exists.

Not a check that every colour in the document is in the stylesheet, because
the document legitimately names colours that are not NextTex's: NexusQC's
accent, the indigo every AI-built app reaches for, the one this app is
explicitly not.  So the rule is narrower and is the one that actually broke:
a colour the document presents as *ours*, by naming it beside a token, has
to be a colour the stylesheet sets.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: Colours the document names as somebody else's, on purpose.
NOT_OURS = {"#6e8cff", "#6366F1", "#FFFFFF", "#ffffff", "#000000"}

TOKENS = (
    "surround", "surface", "surface-2", "surface-3",
    "ink", "ink-2", "ink-3", "pen", "hint", "error", "warn", "ok",
)


def stylesheet_colours() -> set[str]:
    text = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    return {value.lower() for value in re.findall(r"#[0-9A-Fa-f]{6}", text)}


def documented() -> list[tuple[int, str, str]]:
    """Every hex in the palette section, with the line and its context."""
    text = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    section = text.split("## 2. Palette")[1].split("\n## ")[0]
    offset = text.index("## 2. Palette")
    before = text[:offset].count("\n")
    found = []
    for index, line in enumerate(section.split("\n")):
        for value in re.findall(r"#[0-9A-Fa-f]{6}", line):
            found.append((before + index + 1, value, line.strip()))
    return found


def test_the_palette_section_names_colours_the_stylesheet_actually_sets():
    ours = stylesheet_colours()
    strays = [
        (line, value, context)
        for line, value, context in documented()
        if value not in NOT_OURS and value.lower() not in ours
    ]
    assert not strays, "\n".join(
        f"design.md:{line} says {value}, which styles.css does not set: {context[:90]}"
        for line, value, context in strays
    )


@pytest.mark.parametrize("token", TOKENS)
def test_every_token_the_section_tabulates_is_in_the_stylesheet(token):
    """The other direction, and the cheaper half: a token renamed in the
    stylesheet leaves the table describing something that no longer exists."""
    text = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    assert f"--{token}:" in text


# R-025 and R-026. The sign-in page is server-rendered, because it has to
# draw before the bundle is authorised, and its palette is a copy written
# out by hand. A copy drifts, and this one had: the recovery command was
# drawn in the dimmest ink on the darkest ground, at 4.16:1 against the 4.5
# that twelve-pixel text needs, and the app's own answer to that exact
# pairing, `.nx-on-surround`, cannot reach a page that has no way to import
# the stylesheet.


def block_of(text: str, selector: str) -> dict:
    start = text.index(selector)
    body = text[start:text.index("}", start)]
    return {name: value.lower()
            for name, value in re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", body)}


def auth_pages() -> list[tuple[str, str]]:
    from server.auth_pages import bootstrap_page, lab_sign_in_page, register_page, self_register_page

    return [
        ("lab_sign_in_page", lab_sign_in_page()),
        ("lab_sign_in_page_self_register", lab_sign_in_page(allow_self_register=True)),
        ("self_register_page", self_register_page()),
        ("register_page", register_page()),
        ("bootstrap_page", bootstrap_page()),
    ]


def blocks_of_page(page: str) -> dict:
    """Read each light-dark pair from a standalone auth page."""
    style = page[page.index("<style>"):page.index("</style>")]
    pairs = re.findall(r"--([\w-]+):\s*light-dark\((#[0-9a-fA-F]{6}),\s*(#[0-9a-fA-F]{6})\)", style)
    assert {name for name, _, _ in pairs} >= {"surround", "surface", "ink", "pen", "on-pen"}
    return {
        "light": {name: light.lower() for name, light, _ in pairs},
        "dark": {name: dark.lower() for name, _, dark in pairs},
    }


def channel(hex_value: str, index: int) -> float:
    value = int(hex_value[1 + index * 2:3 + index * 2], 16) / 255
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def ratio(one: str, two: str) -> float:
    def luminance(value):
        return (0.2126 * channel(value, 0) + 0.7152 * channel(value, 1)
                + 0.0722 * channel(value, 2))

    a, b = sorted((luminance(one), luminance(two)), reverse=True)
    return (a + 0.05) / (b + 0.05)


@pytest.mark.parametrize("page_name,page", auth_pages())
def test_the_sign_in_page_uses_the_apps_own_colours(page_name: str, page: str):
    """Every standalone auth page (sign-in, register, bootstrap) uses the exact
    colours styles.css defines for both light and dark themes."""
    sheet_text = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    sheet = {
        "light": block_of(sheet_text, ".nx-theme-light {"),
        "dark": block_of(sheet_text, ".nx-theme-dark {"),
    }
    blocks = blocks_of_page(page)

    wrong = []
    for theme, tokens in blocks.items():
        for name, value in tokens.items():
            expected = sheet[theme].get(name)
            if expected and value != expected:
                wrong.append(f"{page_name} --{name} in {theme}: page {value}, sheet {expected}")
    assert wrong == [], "\n".join(wrong)


@pytest.mark.parametrize("page_name,page", auth_pages())
def test_the_recovery_command_is_readable_on_the_ground_it_sits_on(page_name: str, page: str):
    """Text on --surround uses --ink-2 with at least 4.5:1 contrast in both themes."""
    blocks = blocks_of_page(page)

    assert "color:var(--ink-2)" in page, f"{page_name} missing --ink-2 rule"
    for theme in ("light", "dark"):
        ink = blocks[theme]["ink-2"]
        ground = blocks[theme]["surround"]
        assert ratio(ink, ground) >= 4.5, (
            f"{page_name} --ink-2 on --surround in {theme} is {ratio(ink, ground):.2f}:1"
        )


@pytest.mark.parametrize("page_name,page", auth_pages())
def test_the_front_door_says_what_language_it_is_in(page_name: str, page: str):
    """Every standalone auth page declares <html lang=zh-CN> and closes </html>."""
    assert "<html lang=zh-CN>" in page, f"{page_name} missing <html lang=zh-CN>"
    assert page.rstrip().endswith("</html>"), f"{page_name} missing closing </html>"
