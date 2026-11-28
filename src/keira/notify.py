"""WhatsApp messages that must reach the user outside the 24h window: an approved template first, plain text as fallback.

Meta drops free-form text silently when the user has not written in 24 hours, and with stories paused the user
rarely writes, so reports and share notices go through Utility templates the user created in WhatsApp Manager:
- keira_weekly: "Keira hesabınız için haftalık hesap raporu oluşturuldu." / "Rapor dönemi: {{1}}" /
  "Hesap etkinliği: {{2}}" / "Bu bildirimi hesabınızdaki haftalık rapor ayarı nedeniyle alıyorsunuz." + "— Şükrü"
  (Meta's pre-check flagged the shorter summary-style wordings; the account-notification wording passed)
- keira_update: "📢 Keira hesabında yeni paylaşım: {{1}}. {{2}}" + blank line + "— Şükrü"
"""

import logging

log = logging.getLogger(__name__)

WEEKLY_TEMPLATE = "keira_weekly"
UPDATE_TEMPLATE = "keira_update"
_PARAM_MAX = 900


def _param(text: str) -> str:
    """Meta rejects template parameters with newlines, tabs or 4+ spaces in a row; keep it one bounded line."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= _PARAM_MAX else flat[: _PARAM_MAX - 1] + "…"


def send(wa, template: str, params: list[str], fallback_text: str) -> bool:
    """True when something was sent; never raises."""
    try:
        wa.send_template(template, "tr", [_param(p) for p in params])
        return True
    except Exception:  # noqa: BLE001 - template missing or not approved yet: try plain text
        log.info("template %s not sent, falling back to text", template)
    try:
        wa.send_text(fallback_text)
        return True
    except Exception:  # noqa: BLE001
        log.exception("message not sent")
        return False
