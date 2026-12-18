from decimal import Decimal

from django import template
from django.utils.html import format_html

from core.services import money

register = template.Library()

# Emoji keep the app dependency-free (no CDN, strict CSP). Swap for an SVG sprite by editing this table.
ICONS = {
    "time": "🕒", "project": "📁", "task": "⌨️", "rate": "💲", "report": "📊", "admin": "🔑",
    "logout": "🚶", "login": "🔒", "home": "🏠", "start": "▶️", "stop": "⏹️", "pause": "⏸️",
    "resume": "▶️", "edit": "✏️", "export": "📤", "client": "🏢", "delete": "🗑️", "audit": "🛡️",
}


@register.simple_tag
def icon(name):
    return format_html('<span class="icon" aria-hidden="true">{}</span>', ICONS.get(name, ""))


@register.filter
def dur(value):
    """timedelta -> H:MM:SS"""
    if value is None:
        return "—"
    total = int(value.total_seconds())
    sign = "-" if total < 0 else ""
    total = abs(total)
    return f"{sign}{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"


@register.filter
def dollars(value):
    if value is None:
        return "—"
    return f"${money(value):,.2f}"


@register.filter
def plain(value):
    """Locale-independent number for data attributes."""
    if isinstance(value, Decimal):
        return str(value)
    return f"{value:.3f}" if isinstance(value, float) else str(value)


@register.filter
def secs(value):
    return f"{value.total_seconds():.3f}"


@register.filter
def dur_between(end, start):
    return dur(end - start)
