"""
Airline Edge Pro — Email Distribution
Renders and sends HTML signal reports via SMTP (Gmail, Outlook, any provider).
"""

from __future__ import annotations

import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

log = logging.getLogger(__name__)

CATEGORY_ICONS = {
    "Labor":       "✊",
    "Guidance":    "📊",
    "Revenue":     "💰",
    "Corporate":   "🏢",
    "Operational": "✈",
    "Regulatory":  "⚖",
    "Fleet":       "🛫",
    "Internal":    "🔒",
}

LEVEL_STYLE = {
    "LEVEL 4": {"border": "#FF4444", "badge_bg": "#3D0A0A", "badge_color": "#FF4444"},
    "LEVEL 3": {"border": "#F0A500", "badge_bg": "#3D2000", "badge_color": "#F0A500"},
}


def _conf_pips(score: int, color: str) -> str:
    pips = []
    for i in range(1, 6):
        bg = color if i <= score else "#1A2E4A"
        pips.append(
            f'<span style="display:inline-block;width:5px;height:14px;'
            f'background:{bg};border-radius:1px;margin-right:2px;"></span>'
        )
    return "".join(pips)


def _signal_card(signal: dict) -> str:
    level  = signal.get("alert_level", "LEVEL 3")
    style  = LEVEL_STYLE.get(level, LEVEL_STYLE["LEVEL 3"])
    cat    = signal.get("category", "")
    icon   = CATEGORY_ICONS.get(cat, "📌")
    conf   = min(5, max(0, int(signal.get("confidence", 0))))
    pips   = _conf_pips(conf, style["badge_color"])
    terms  = signal.get("insider_terms", [])
    tags   = "".join(
        f'<span style="display:inline-block;font-family:monospace;font-size:10px;'
        f'color:#F0A500;background:rgba(240,165,0,0.1);padding:2px 7px;'
        f'border-radius:2px;border:1px solid rgba(240,165,0,0.25);margin:2px;">{t}</span>'
        for t in terms
    ) if terms else ""

    return f"""
<div style="margin:0 0 16px 0;background:#0C1524;border:1px solid {style['border']};
            border-radius:6px;overflow:hidden;">

  <!-- card header -->
  <div style="padding:10px 16px;background:rgba(0,0,0,0.35);
              border-bottom:1px solid {style['border']};">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
      <span style="font-family:monospace;font-size:10px;font-weight:700;
                   letter-spacing:.08em;color:{style['badge_color']};
                   padding:3px 8px;border:1px solid {style['badge_color']};border-radius:2px;">
        {level}
      </span>
      <span style="font-weight:700;font-size:14px;color:#E8EDF5;">
        {signal.get('carrier', '')}
      </span>
      <span style="font-size:12px;color:#6B7E96;">
        {icon} {cat}
      </span>
    </div>
    <div style="margin-top:5px;font-size:13px;font-weight:500;color:#C8D4E4;">
      {signal.get('headline', '')}
    </div>
    <div style="margin-top:4px;font-family:monospace;font-size:9px;
                color:#3D5276;letter-spacing:.12em;">
      {signal.get('subforum', '')} · {signal.get('post_date', '')} · by {signal.get('author', '')}
    </div>
  </div>

  <!-- card body -->
  <div style="padding:12px 16px;">

    <!-- quote block -->
    <div style="border-left:2px solid {style['border']};padding-left:12px;
                font-family:monospace;font-size:11px;color:#8A9BB5;
                font-style:italic;line-height:1.75;margin-bottom:12px;">
      &ldquo;{signal.get('signal_quote', '')}&rdquo;
    </div>

    <!-- insider terms -->
    {f'<div style="margin-bottom:10px;">' + tags + '</div>' if tags else ''}

    <!-- analyst note -->
    <div style="background:rgba(0,0,0,0.25);border-radius:4px;padding:10px 14px;margin-bottom:12px;">
      <div style="font-family:monospace;font-size:9px;letter-spacing:.14em;
                  color:#3D5276;margin-bottom:5px;">ANALYST NOTE</div>
      <div style="font-size:12px;line-height:1.65;color:#C8D4E4;">
        {signal.get('analyst_note', '')}
      </div>
    </div>

    <!-- confidence + link -->
    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;">
      <div>
        <span style="font-family:monospace;font-size:9px;color:#3D5276;
                     letter-spacing:.12em;margin-right:6px;">CONF</span>
        {pips}
        <span style="font-family:monospace;font-size:10px;
                     color:{style['badge_color']};margin-left:4px;">{conf}/5</span>
      </div>
      <a href="{signal.get('url', '#')}"
         style="font-family:monospace;font-size:10px;color:{style['badge_color']};
                text-decoration:none;letter-spacing:.08em;">
        → VIEW ORIGINAL POST
      </a>
    </div>
  </div>
</div>"""


def _forum_section(forum_name: str, signals: list[dict]) -> str:
    if not signals:
        return ""
    l4 = sum(1 for s in signals if s.get("alert_level") == "LEVEL 4")
    l3 = sum(1 for s in signals if s.get("alert_level") == "LEVEL 3")
    cards = "".join(_signal_card(s) for s in signals)
    count_html = ""
    if l4:
        count_html += f'<span style="color:#FF4444;font-family:monospace;font-size:10px;">{l4} L4</span> &nbsp;'
    if l3:
        count_html += f'<span style="color:#F0A500;font-family:monospace;font-size:10px;">{l3} L3</span>'

    return f"""
<div style="margin-bottom:28px;">
  <div style="display:flex;align-items:center;justify-content:space-between;
              border-bottom:1px solid #1A2E4A;padding-bottom:8px;margin-bottom:14px;">
    <span style="font-family:monospace;font-size:11px;letter-spacing:.1em;color:#C8D4E4;">
      📡 {forum_name.upper()}
    </span>
    <span>{count_html}</span>
  </div>
  {cards}
</div>"""


def render_html_report(result: dict) -> str:
    ts     = result.get("scan_timestamp", "")[:19].replace("T", " ")
    hours  = result.get("hours_covered", 48)
    total  = result.get("total_signals", 0)
    counts = result.get("posts_scraped", {})
    by_f   = result.get("signals_by_forum", {})

    l4_total = sum(
        sum(1 for s in sigs if s.get("alert_level") == "LEVEL 4")
        for sigs in by_f.values()
    )
    total_posts = sum(counts.values())

    forum_html = "".join(
        _forum_section(name, sigs)
        for name, sigs in by_f.items()
        if sigs
    )
    if not forum_html:
        forum_html = (
            '<div style="text-align:center;font-family:monospace;font-size:12px;'
            'color:#3D5276;padding:24px;">NO MATERIAL SIGNALS IN THIS SCAN WINDOW</div>'
        )

    def stat_box(value, label, color):
        return (
            f'<div style="background:rgba(255,255,255,.03);border:1px solid {color};'
            f'border-radius:4px;padding:10px 16px;text-align:center;display:inline-block;margin-right:12px;">'
            f'<div style="font-family:monospace;font-size:20px;font-weight:700;color:{color};">{value}</div>'
            f'<div style="font-size:9px;letter-spacing:.12em;color:{color};margin-top:2px;">{label}</div>'
            f'</div>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Airline Edge Signal Report</title></head>
<body style="margin:0;padding:0;background:#070C18;font-family:'Inter',system-ui,sans-serif;">
<div style="max-width:700px;margin:0 auto;padding:24px 16px;">

  <!-- header -->
  <div style="background:#0C1524;border:1px solid #1A2E4A;border-radius:8px;
              padding:16px 20px;margin-bottom:20px;">
    <div style="font-family:monospace;font-size:15px;font-weight:700;
                color:#F0A500;letter-spacing:.1em;">✈ AIRLINE EDGE INTELLIGENCE</div>
    <div style="font-size:12px;color:#6B7E96;margin-top:3px;">
      Signal Report · {ts} UTC · Last {hours}h · {total_posts} posts scanned
    </div>
    <div style="margin-top:14px;">
      {stat_box(l4_total, 'LEVEL 4', '#FF4444')}
      {stat_box(total - l4_total, 'LEVEL 3', '#F0A500')}
      {stat_box(total_posts, 'POSTS', '#3D5276')}
    </div>
  </div>

  <!-- signals -->
  {forum_html}

  <!-- footer -->
  <div style="border-top:1px solid #1A2E4A;padding-top:10px;
              text-align:center;font-family:monospace;font-size:9px;
              color:#2D4060;letter-spacing:.1em;">
    AIRLINE EDGE INTELLIGENCE · AUTO-GENERATED · NOT INVESTMENT ADVICE
  </div>
</div>
</body></html>"""


def send_report(
    result: dict,
    to_email: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_pass: str,
    from_email: Optional[str] = None,
) -> bool:
    """Send an HTML signal report to the specified email address."""
    sender  = from_email or smtp_user
    total   = result.get("total_signals", 0)
    ts_date = result.get("scan_timestamp", "")[:10]
    subject = f"✈ Airline Edge — {total} Signal{'s' if total != 1 else ''} · {ts_date}"

    msg = MIMEMultipart("alternative")
    msg["From"]    = f"Airline Edge <{sender}>"
    msg["To"]      = to_email
    msg["Subject"] = subject
    msg.attach(MIMEText(render_html_report(result), "html"))

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port) as srv:
                srv.login(smtp_user, smtp_pass)
                srv.sendmail(sender, to_email, msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port) as srv:
                srv.ehlo()
                srv.starttls()
                srv.login(smtp_user, smtp_pass)
                srv.sendmail(sender, to_email, msg.as_string())
        log.info(f"Report dispatched → {to_email}")
        return True
    except Exception as e:
        log.error(f"Email failed: {e}")
        return False
