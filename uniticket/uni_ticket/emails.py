import re

from django.conf import settings
from django.template.loader import render_to_string
from django.utils.html import escape, format_html, urlize
from django.utils.safestring import mark_safe
from django.utils.text import capfirst
from django.utils.translation import gettext as _

from uni_ticket.settings import EMAIL_LOGO_URL, EMAIL_PRIMARY_COLOR


EMAIL_TEMPLATE = "email/notification.html"

# Longer sentences are kept in the text instead of becoming the button label
ACTION_LABEL_MAX_LENGTH = 60

# "-------------------" (text-only separators)
SEPARATOR_REGEX = re.compile(r"^-{5,}$")
# " - ticket subject (http://...)", as built by send_summary_email
LIST_LINK_REGEX = re.compile(r"^- (?P<text>.+) \((?P<url>https?://[^\s()]+)\)$")
# "Oggetto: ..."
LABEL_REGEX = re.compile(r"^(?P<label>[^\W\d_][\w ]{0,24}): (?P<value>.+)$")


def _linkify(text):
    """Escapes the text and turns its URLs into styled links."""
    # The text is escaped by urlize, so "<a " can only be a generated link
    html = urlize(text, nofollow=False, autoescape=True).replace(
        "<a ",
        f'<a style="color:{escape(EMAIL_PRIMARY_COLOR)};word-break:break-all;" '
    )
    return mark_safe(html)  # nosec B308 B703


def _render_line(line):
    """Returns the safe HTML of a single line of text."""
    match = LIST_LINK_REGEX.match(line)
    if match:
        return format_html(
            '&bull;&nbsp;<a href="{}" style="color:{};">{}</a>',
            match["url"], EMAIL_PRIMARY_COLOR, match["text"]
        )
    match = LABEL_REGEX.match(line)
    if match:
        return format_html(
            "<strong>{}:</strong> {}", match["label"], _linkify(match["value"])
        )
    return _linkify(line)


def _text_to_paragraphs(text):
    """
    Converts plain text to a list of paragraphs, each one a list of
    safe HTML lines. Text-only separators are dropped.
    """
    paragraphs = [[]]
    for line in str(text).splitlines():
        line = line.strip()
        if not line or SEPARATOR_REGEX.match(line):
            paragraphs.append([])
            continue
        paragraphs[-1].append(_render_line(line))
    return [paragraph for paragraph in paragraphs if paragraph]


def _extract_action(body, action_url):
    """
    Moves the action URL out of the body, to show it as a button.

    The sentence around the URL ("Clicca qui {url} per prenderne visione.")
    becomes the button label. If it is too long it is left in the body.

    Returns:
        A tuple (body, label), with an empty label if there is no usable one.
    """
    lines = body.splitlines()
    for index, line in enumerate(lines):
        if action_url not in line.split() and f"<{action_url}>" not in line:
            continue
        label = line.replace(f"<{action_url}>", "").replace(action_url, "")
        label = " ".join(label.split()).rstrip(".: ")
        if len(label) > ACTION_LABEL_MAX_LENGTH:
            return body, ""
        del lines[index]
        return "\n".join(lines), "" if label.lower() == "url" else label
    return body, ""


def render_email_html(subject, body, header="", footer="",
                      action_url="", action_label=""):
    """
    Renders the HTML version of a plain text email.

    All the texts are escaped: they can contain data entered by the users.

    Args:
        subject: Email subject, used as title (without the hostname prefix).
        body: Formatted plain text body.
        header: Formatted plain text header.
        footer: Formatted plain text footer.
        action_url: The main link of the message, shown as a button.
        action_label: Button label, if the body has no usable sentence.

    Returns:
        The HTML document.
    """
    body = str(body)
    action_url = str(action_url or "")
    if action_url:
        body, label = _extract_action(body, action_url)
        action_label = label or action_label or _("Apri la richiesta")

    return render_to_string(EMAIL_TEMPLATE, {
        "title": capfirst(str(subject).removeprefix(f"{settings.HOSTNAME} - ")),
        "hostname": settings.HOSTNAME,
        "header": _text_to_paragraphs(header),
        "body": _text_to_paragraphs(body),
        "footer": _text_to_paragraphs(footer),
        "action_url": action_url,
        "action_label": action_label,
        "logo_url": EMAIL_LOGO_URL,
        "primary_color": EMAIL_PRIMARY_COLOR,
    })
