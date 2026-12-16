"""Apply the DAWAM palette and offline fonts to diagram HTML."""

import argparse
import re
from base64 import b64encode
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONT_DIR = ROOT / "frontend/node_modules/geist/dist/fonts"
SANS = "'Geist', system-ui, sans-serif"
MONO = "'Geist Mono', ui-monospace, monospace"

# Match the original viewer identifiers in generated diagrams.
VIEWER_PREFIX = "arc" + "hify"
PRESET_CONTROL = re.escape(f"{VIEWER_PREFIX.capitalize()}.preset")
FONT_BLOCK_START = f'<style id="{VIEWER_PREFIX}-fonts">'

# The unscoped attribute selectors also match the viewer's export colour probes.
# Media rules keep these selectors out of the copied SVG stylesheet. The
# exporter resolves the variables first and writes them into the SVG itself.
THEME = """
/* DAWAM colours from frontend/src/app/theme.css. */
@media screen, print {
  [data-preset="dawam"][data-theme] {
    --bg: #fafafa; --grid: #f4f4f5; --canvas-dot: #e6e6e9;
    --text: #16161a; --text-muted: #5f5f6b; --text-dim: #a1a1aa; --text-faint: #71717a;
    --panel: #ffffff; --panel-border: #e6e6e9; --lane-fill: #f4f4f5; --lane-stroke: #d4d4d8;
    --arrow: #71717a; --arrow-emphasis: #0f766e; --mask: #ffffff;
    --frontend-fill: #ebf5fb; --frontend-stroke: #0369a1;
    --backend-fill: #e6f3f1; --backend-stroke: #0f766e;
    --database-fill: #ecf8f1; --database-stroke: #15803d;
    --cloud-fill: #f4f4f5; --cloud-stroke: #16161a;
    --security-fill: #fceeee; --security-stroke: #b91c1c;
    --messagebus-fill: #fcf4eb; --messagebus-stroke: #b45309;
    --external-fill: #fafafa; --external-stroke: #71717a;
    --toolbar-bg: #ffffff; --toolbar-border: #e6e6e9; --toolbar-text: #16161a;
    --toolbar-hover: #f4f4f5; --toolbar-menu-bg: #ffffff;
    color-scheme: light;
  }
}
@media screen {
  [data-preset="dawam"][data-theme="dark"] {
    --bg: #0b0b0f; --grid: #1c1c23; --canvas-dot: #25252d;
    --text: #ededf0; --text-muted: #a1a1aa; --text-dim: #71717a; --text-faint: #8b8b95;
    --panel: #111116; --panel-border: #25252d; --lane-fill: #1c1c23; --lane-stroke: #34343d;
    --arrow: #8b8b95; --arrow-emphasis: #2dd4bf; --mask: #111116;
    --frontend-fill: #10202b; --frontend-stroke: #38bdf8;
    --backend-fill: #0e2826; --backend-stroke: #2dd4bf;
    --database-fill: #13241d; --database-stroke: #4ade80;
    --cloud-fill: #1c1c23; --cloud-stroke: #ededf0;
    --security-fill: #27171b; --security-stroke: #f87171;
    --messagebus-fill: #282112; --messagebus-stroke: #fbbf24;
    --external-fill: #111116; --external-stroke: #8b8b95;
    --toolbar-bg: #111116; --toolbar-border: #25252d; --toolbar-text: #ededf0;
    --toolbar-hover: #17171d; --toolbar-menu-bg: #17171d;
    color-scheme: dark;
  }
}
@media print {
  [data-preset="dawam"][data-theme] {
    --bg: #ffffff; --grid: transparent; --canvas-dot: transparent;
  }
  html[data-preset="dawam"] .diagram-container,
  .card { background: var(--panel); border-color: var(--panel-border); }
  h1, .subtitle { color: var(--text); }
}
[data-theme="dark"] .toolbar #btn-theme::before { background: var(--grid); }
[data-theme="dark"] .toolbar #btn-theme::after { background: var(--toolbar-menu-bg); }
[data-theme="dark"] .toolbar #theme-icon { color: var(--toolbar-text); }
[data-theme="dark"] .toolbar .export-menu { border-color: var(--toolbar-border); }
html[data-preset="dawam"][data-theme="dark"] .diagram-container > svg .c-lane-rule {
  stroke: var(--panel-border);
}
.c-region { fill: color-mix(in srgb, var(--cloud-stroke) 5%, transparent); }
""".strip()

# Recognisable code in text labels. The expressions avoid natural-language
# slashes and parentheses and leave product names such as Next.js in Geist.
CODE_LABEL = re.compile(
    r"\b[a-z][\w]*\([\w, ]*\)"
    r"|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[a-z]+_\*"
    r"|\b[A-Z][a-zA-Z0-9]*(?:Service|Gateway|Registry|Panel|Outcome|Search|User|Scan)"
    r"(?:\.[a-zA-Z_]\w*)?\b"
    r"|(?<![\w/])(?:…/|/)[\w*.-]+(?:/[\w*.-]+)*"
)


FONT_LICENSE = """/*
Geist and Geist Mono
Copyright (c) 2023 Vercel, in collaboration with basement.studio
Copyright 2024 The Geist Project Authors (https://github.com/vercel/geist-font.git)

https://github.com/vercel/geist-font/blob/main/LICENSE.txt

-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
*/"""


def font_styles() -> str:
    """Use the same variable WOFF2 font files as the frontend."""
    faces = [FONT_LICENSE]
    for family, path in (
        ("Geist", "geist-sans/Geist-Variable.woff2"),
        ("Geist Mono", "geist-mono/GeistMono-Variable.woff2"),
    ):
        data = b64encode((FONT_DIR / path).read_bytes()).decode("ascii")
        faces.append(
            f"    @font-face {{ font-family: '{family}'; font-style: normal; "
            "font-weight: 100 900; font-display: swap;\n"
            f'      src: url("data:font/woff2;base64,{data}") format("woff2"); }}'
        )
    return "\n".join(faces)


def format_code_labels(match: re.Match[str]) -> str:
    def format_text(label: re.Match[str]) -> str:
        tag, attributes, value = label.groups()
        # Preserve the source bytes, including the spelling of HTML entities.
        if unescape(value) != value:
            return label[0]
        classes = re.search(r'\bclass="([^"]*)"', attributes)
        if classes and "mono" in classes[1].split():
            return label[0]
        if CODE_LABEL.fullmatch(value):
            if classes:
                attributes = attributes[: classes.end(1)] + " mono" + attributes[classes.end(1) :]
            else:
                attributes += ' class="mono"'
        else:
            value = CODE_LABEL.sub(r'<tspan class="mono">\g<0></tspan>', value)
        return f"<{tag}{attributes}>{value}</{tag}>"

    return re.sub(r"<(text|tspan)\b([^>]*)>([^<]+)</\1>", format_text, match[0])


def update_styles(match: re.Match[str]) -> str:
    css = match[0].replace('data-preset="classic"', 'data-preset="dawam"')
    if css.startswith('<style id="'):
        return css
    css = css.replace(
        ':is([data-preset="dawam"], [data-preset="signal-flow"], [data-preset="editorial"])',
        '[data-preset="dawam"]',
    )
    css = re.sub(r"(?ms)^    /\* =+\n       SIGNAL FLOW .*?(?=^    \* \{)", "", css)
    retired = r'(?:html|svg)[^\n{}]*\[data-preset="(?:signal-flow|blueprint|editorial)"\][^\n{}]*'
    css = re.sub(rf"(?m)^(?:[ \t]*{retired},\n)*[ \t]*{retired}\{{[^{{}}]*\}}[ \t]*\n", "", css)
    css = re.sub(
        rf"(?ms)^    @keyframes {VIEWER_PREFIX}-(?:blueprint-node-pulse|editorial-node-pulse|signal-scan)"
        r" \{.*?^    \}\n",
        "",
        css,
    )
    css = re.sub(
        r"(?ms)^    \.toolbar #btn-preset \{.*?"
        r'(?=^    \[data-theme="dark"\] \.toolbar \.preset-menu,)',
        "",
        css,
    )
    css = re.sub(r"(?ms)^    \.preset-menu-heading \{.*?(?=^    \.motion-control-dot \{)", "", css)
    css = re.sub(r"(?m)^ +[^{}\n]*(?:\.preset-wrap|\.preset-menu)[^{}\n]*,\n", "", css)
    css = re.sub(r"(?m)^    \.toolbar \.preset-menu[^{}\n]*\{[^{}\n]*\}\n", "", css)
    return css.replace("#preset-label, ", "")


def update_diagram(html: str, fonts: str) -> str:
    # Replace only the preset controls and their handlers. Leave the diagram
    # data and renderer intact, and keep the classic preset's structural CSS.
    html = re.sub(r'(?ms)^    <div class="preset-wrap">.*?^    </div>\n', "", html)
    html = re.sub(
        r"(?ms)^    /\* =+\n       Visual style try-on .*?^    \}\)\(\);\n\n",
        "",
        html,
    )
    html = re.sub(
        rf"(?m)^      if \({PRESET_CONTROL} .*\{{\n"
        rf"        {PRESET_CONTROL}\.close\(false\);\n      \}}\n",
        "",
        html,
    )
    html = re.sub(
        r"(?m)^      \} else if \(e.key === "
        rf"(?:'s' \|\| e.key === 'S'|'Escape' && {PRESET_CONTROL}\.isOpen\(\))\) \{{\n"
        rf"        e.preventDefault\(\);\n        {PRESET_CONTROL}\.(?:cycle\(\)|close\(true\));\n",
        "",
        html,
    )
    html = re.sub(
        rf"(?m)^ +(?:if \({PRESET_CONTROL} && {PRESET_CONTROL}\.isOpen\(\)\) "
        rf"{PRESET_CONTROL}\.close\(false\);"
        rf"|if \(action === 'preset'\) return {PRESET_CONTROL}\.cycle\(\);"
        r"|s: 'preset',|S -> cycle visual style)\n",
        "",
        html,
    )
    html = html.replace("<span><kbd>S</kbd> Style</span>", "")
    html = re.sub(
        r',"viewer\.(?:preset\.[^"]+|guide\.shortcut\.style)":"(?:\\.|[^"\\])*"',
        "",
        html,
    )
    html = re.sub(r'\n[ \t]+data-preset-badge-[\w-]+="[^"]*"', "", html)

    html = re.sub(r"<style\b[^>]*>.*?</style>", update_styles, html, flags=re.S)
    html = re.sub(r'(<html\b[^>]*\bdata-preset=")[^"]+', r"\g<1>dawam", html, count=1)
    html = re.sub(r'(<svg\b[^>]*\bdata-preset=")[^"]+', r"\g<1>dawam", html, count=1)
    html = re.sub(r"<svg viewBox[^>]*>.*?</svg>", format_code_labels, html, count=1, flags=re.S)
    html = html.replace(
        "getAttribute('data-preset') || 'classic'", "getAttribute('data-preset') || 'dawam'"
    )
    html = re.sub(r'(?m) \+\n +"svg\[data-preset=\\"blueprint\\"\].*?";', ";", html)
    html = re.sub(r"font-family: 'JetBrains Mono'[^;]+;", f"font-family: {SANS};", html)
    html = re.sub(r"font-family: -apple-system[^;]+;", f"font-family: {SANS};", html)
    html = re.sub(r"'JetBrains Mono', ui-monospace[^\"]+", SANS, html)
    html = re.sub(
        rf"(?s){FONT_BLOCK_START}.*?</style>",
        lambda _: f"{FONT_BLOCK_START}\n{fonts}\n  </style>",
        html,
        count=1,
    )
    theme = (
        f'<style id="dawam-theme">\n{THEME}\n'
        "code, pre, kbd, .diagram-guide kbd, .node-finder kbd, .export-menu-header kbd,\n"
        f".mono, svg .mono {{ font-family: {MONO}; }}\n"
        "  </style>"
    )
    if '<style id="dawam-theme">' in html:
        return re.sub(r'(?s)<style id="dawam-theme">.*?</style>', theme, html, count=1)
    return html.replace("</head>", f"  {theme}\n</head>", 1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "diagrams", nargs="*", type=Path, help="HTML files (default: all interactive diagrams)"
    )
    args = parser.parse_args()
    diagrams = args.diagrams or sorted(
        path
        for path in (ROOT / "docs/architecture").glob("*/*.html")
        if path.parent.name != "database"
    )
    fonts = font_styles()
    for path in diagrams:
        original = path.read_bytes().decode("utf-8")
        if FONT_BLOCK_START not in original:
            parser.error(f"{path} has no diagram font block")
        themed = update_diagram(original, fonts)
        if themed != original:
            path.write_bytes(themed.encode("utf-8"))


if __name__ == "__main__":
    main()
