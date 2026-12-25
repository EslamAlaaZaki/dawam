"""Render DAWAM's shared transactional email layout and its plain-text alternative."""

from collections.abc import Sequence
from html import escape

from dawam.platform.email import LOGO_CONTENT_ID, EmailMessage

_TABLE = 'role="presentation" border="0" cellpadding="0" cellspacing="0"'
_FONT = "system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif"


def render_email(
    *,
    to: str,
    subject: str,
    heading: str,
    paragraphs: Sequence[str],
    button: tuple[str, str] | None = None,
    footnote: str | None = None,
) -> EmailMessage:
    """Build both bodies from the same copy. A button pairs its label with its URL."""
    text_parts = list(paragraphs)
    paragraphs_html = "\n".join(
        '<p dir="auto" style="margin:0 0 20px;font-size:15px;line-height:1.6;'
        f'overflow-wrap:anywhere">{escape(paragraph)}</p>'
        for paragraph in paragraphs
    )
    button_html = ""
    if button is not None:
        label, url = button
        text_parts.append(url)
        url_html = escape(url)
        button_html = f"""
<table {_TABLE} class="action"><tr>
<td class="button" align="center" bgcolor="#0f766e"
    style="background-color:#0f766e;border-radius:6px;mso-padding-alt:11px 22px">
<a class="button-link" href="{url_html}" dir="auto"
   style="display:block;padding:11px 22px;color:#fff;font-size:15px;line-height:1.5;
          font-weight:600;text-decoration:none;mso-padding-alt:0">{escape(label)}</a>
</td></tr></table>
<p class="fallback" dir="ltr"
   style="margin:24px 0 0;padding-top:18px;border-top:1px solid #e6e6e9;
          color:#5f5f6b;font-size:13px;line-height:1.6">
If the button does not work, copy this link into your browser:<br>
<a class="link" href="{url_html}"
   style="color:#0f766e;word-wrap:break-word;overflow-wrap:anywhere;
          word-break:break-all">{url_html}</a>
</p>"""
    footnote_html = ""
    if footnote is not None:
        text_parts.append(footnote)
        footnote_html = (
            '<p class="footnote" dir="auto" style="margin:16px 4px 0;color:#5f5f6b;'
            f'font-size:13px;line-height:1.5;overflow-wrap:anywhere">{escape(footnote)}</p>'
        )

    html = f"""<!doctype html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>{escape(subject)}</title>
<style>
  @media (prefers-color-scheme: dark) {{
    .stage {{ background-color:#1c1c23 !important; color:#ededf0 !important; }}
    .card, .brand {{ color:#ededf0 !important; }}
    .card {{ background-color:#17171d !important; border-color:#25252d !important; }}
    .fallback {{ border-color:#25252d !important; }}
    .fallback, .footnote {{ color:#a1a1aa !important; }}
    .link {{ color:#2dd4bf !important; }}
    .button {{ background-color:#2dd4bf !important; }}
    .button-link {{ color:#0b0b0f !important; }}
  }}
  @media (max-width: 480px) {{
    .card {{ padding:24px 20px !important; }}
    .action {{ width:100% !important; }}
  }}
</style>
</head>
<body style="margin:0;padding:0;font-family:{_FONT}">
<table {_TABLE} class="stage" width="100%" bgcolor="#f4f4f5"
       style="background-color:#f4f4f5;color:#16161a;font-family:{_FONT}">
<tr><td align="center" style="padding:32px 16px">
<!--[if mso]><table {_TABLE} width="560"><tr><td><![endif]-->
<table {_TABLE} width="100%" style="max-width:560px;table-layout:fixed">
<tr><td align="left" style="padding-bottom:16px">
<table {_TABLE}><tr>
<td width="26" valign="middle">
<img src="cid:{LOGO_CONTENT_ID}" width="26" height="26" alt="" style="display:block;border:0">
</td>
<td class="brand" valign="middle"
    style="padding-left:9px;color:#16161a;font-size:16px;font-weight:600">DAWAM</td>
</tr></table>
</td></tr>
<tr><td class="card" align="left" bgcolor="#ffffff"
        style="background-color:#fff;border:1px solid #e6e6e9;border-radius:8px;
               padding:32px;color:#16161a">
<h1 dir="auto" style="margin:0 0 12px;font-size:20px;line-height:1.35;
                      font-weight:600;overflow-wrap:anywhere">{escape(heading)}</h1>
{paragraphs_html}
{button_html}
</td></tr>
<tr><td align="left">{footnote_html}</td></tr>
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table>
</body>
</html>"""
    return EmailMessage(to=to, subject=subject, body="\n\n".join(text_parts), html=html)
