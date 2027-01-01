"""HTML email notifications for paper trades.

Settings come from `.env` (or environment variables):
    SMTP_HOST=smtp.gmail.com          # default
    SMTP_PORT=587                     # 587 = STARTTLS (default), 465 = SSL
    SMTP_USER=you@gmail.com
    SMTP_PASSWORD=abcd efgh ijkl mnop # for Gmail: an App Password, not your normal password
    EMAIL_TO=you@gmail.com            # comma-separated for several people
    EMAIL_FROM=                       # optional, defaults to SMTP_USER

Without SMTP_USER / SMTP_PASSWORD / EMAIL_TO, emails are saved as HTML files in
paper/emails/ instead of being sent, so you can still look at them.
"""
import html
import os
import smtplib
import ssl
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Optional

import pandas as pd

from .dhan import load_env

GREEN, RED, AMBER = "#0f9d58", "#d93025", "#e37400"
INK, MUTED, LINE, BG, CARD = "#1f2328", "#667085", "#e6e8eb", "#f4f6f8", "#ffffff"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

REASONS = {"stop": "Stop-loss hit", "vwap": "Closed across VWAP", "time": "3:10 PM square-off",
           "T1": "Target 1 (half booked)", "T2": "Target 2", "trail": "Trailing stop (9 EMA)",
           "breakeven": "Stop at entry after T1", "eod": "Data ended",
           "vwap_target": "Reached VWAP (target)"}


def rs(x: float, sign: bool = False) -> str:
    """Indian-style rupee formatting: Rs 1,23,456."""
    neg = x < 0
    x = abs(round(float(x)))
    s = str(int(x))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    pre = "-" if neg else ("+" if sign and x > 0 else "")
    return f"{pre}₹{s}"


def px(x: float) -> str:
    return f"{x:,.2f}"


def pnl_color(x: float) -> str:
    return GREEN if x > 0 else RED if x < 0 else MUTED


# ---------------- building blocks ----------------
def _targets(t):
    """Target rows for one trade."""
    if t.target_vwap:
        return [("Target", f"VWAP (was {px(t.t1)} at the signal)", GREEN)]
    return [("Target 1 (book half)", px(t.t1), GREEN), ("Target 2", px(t.t2), GREEN)]


def _shell(title: str, subtitle: str, body: str, accent: str = INK) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title></head>
<body style="margin:0;padding:0;background:{BG};font-family:{FONT};color:{INK};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{BG};padding:24px 12px;">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;">
<tr><td style="background:{CARD};border-radius:14px 14px 0 0;border-top:5px solid {accent};padding:22px 24px 14px;">
  <div style="font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:{MUTED};font-weight:600;">Paper trade · simulated</div>
  <div style="font-size:22px;font-weight:700;margin-top:4px;">{title}</div>
  <div style="font-size:14px;color:{MUTED};margin-top:4px;">{subtitle}</div>
</td></tr>
<tr><td style="background:{CARD};border-radius:0 0 14px 14px;padding:4px 24px 24px;">{body}</td></tr>
<tr><td style="padding:14px 8px;font-size:11px;color:{MUTED};text-align:center;line-height:1.5;">
  Simulated fills from your intraday strategy. No order was placed with your broker.<br>Educational, not investment advice.
</td></tr>
</table></td></tr></table></body></html>"""


def _kpis(items) -> str:
    """items: list of (label, value, color)."""
    w = int(100 / max(1, len(items)))
    cells = "".join(
        f"""<td width="{w}%" style="padding:6px;"><div style="background:{BG};border-radius:10px;padding:12px 10px;text-align:center;">
        <div style="font-size:11px;color:{MUTED};text-transform:uppercase;letter-spacing:.05em;">{label}</div>
        <div style="font-size:19px;font-weight:700;color:{color};margin-top:4px;">{value}</div></div></td>"""
        for label, value, color in items)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:10px -6px;"><tr>{cells}</tr></table>'


def _rows(pairs) -> str:
    trs = "".join(
        f"""<tr><td style="padding:8px 0;border-bottom:1px solid {LINE};color:{MUTED};font-size:14px;">{k}</td>
        <td style="padding:8px 0;border-bottom:1px solid {LINE};text-align:right;font-size:14px;font-weight:600;color:{c or INK};">{v}</td></tr>"""
        for k, v, c in pairs)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:8px;">{trs}</table>'


def _h(text: str) -> str:
    return f'<div style="font-size:13px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:{MUTED};margin:22px 0 4px;">{text}</div>'


def _side_badge(side: str) -> str:
    long = side == "BUY"
    return (f'<span style="display:inline-block;padding:3px 10px;border-radius:20px;font-size:12px;font-weight:700;'
            f'background:{"#e6f4ea" if long else "#fce8e6"};color:{GREEN if long else RED};">{"LONG" if long else "SHORT"}</span>')


def _trade_table(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return f'<div style="color:{MUTED};font-size:14px;padding:8px 0;">No trades.</div>'
    head = "".join(f'<th style="text-align:{a};padding:8px 6px;font-size:11px;color:{MUTED};text-transform:uppercase;border-bottom:2px solid {LINE};">{h}</th>'
                   for h, a in [("Stock", "left"), ("Side", "left"), ("Entry", "right"), ("Exit", "right"), ("Why", "left"), ("P&L", "right"), ("R", "right")])
    body = ""
    for _, r in df.iterrows():
        c = pnl_color(r["net_pnl"])
        why = " → ".join(REASONS.get(x, x).split(" (")[0] for x in str(r["exit_reason"]).split("+"))
        body += (f'<tr><td style="padding:9px 6px;border-bottom:1px solid {LINE};font-weight:700;font-size:14px;">{html.escape(str(r["symbol"]))}'
                 f'<div style="font-weight:400;font-size:11px;color:{MUTED};">{pd.Timestamp(r["entry_time"]):%H:%M}–{pd.Timestamp(r["exit_time"]):%H:%M}</div></td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};">{_side_badge(r["side"])}</td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};text-align:right;font-size:13px;">{px(r["entry"])}</td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};text-align:right;font-size:13px;">{px(r["avg_exit"])}</td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};font-size:12px;color:{MUTED};">{html.escape(why)}</td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};text-align:right;font-weight:700;color:{c};font-size:14px;">{rs(r["net_pnl"], True)}</td>'
                 f'<td style="padding:9px 6px;border-bottom:1px solid {LINE};text-align:right;color:{c};font-size:13px;">{r["r_multiple"]:+.2f}</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;"><tr>{head}</tr>{body}</table>'


# ---------------- emails ----------------
def entry_email(t, bias: str, capital: float):
    risk = t.risk_per_share * t.qty
    sub = f"🟢 Paper entry: {'BUY' if t.is_long else 'SELL'} {t.symbol} @ {px(t.entry)}"
    body = _kpis([("Entry", px(t.entry), INK), ("Qty", f"{t.qty:,}", INK),
                  ("Risk", rs(risk), RED)])
    body += _rows([
        ("Side", _side_badge(t.side), None),
        ("Stop-loss", px(t.initial_stop), RED),
        *_targets(t),
        ("Position value", rs(t.entry * t.qty), None),
        ("Risk as % of capital", f"{risk / capital * 100:.2f}%", None),
        ("Market bias", bias, None),
        ("Strategy", html.escape(t.setup), None),
        ("Setup", html.escape(t.notes), MUTED),
    ])
    title = f"{t.symbol} · {'Long' if t.is_long else 'Short'} entered"
    html_ = _shell(title, f"{t.entry_time:%A, %d %b %Y · %H:%M} IST", body, GREEN if t.is_long else RED)
    goal = "target VWAP" if t.target_vwap else f"T1 {t.t1:.2f}, T2 {t.t2:.2f}"
    text = (f"Paper entry {t.side} {t.symbol} {t.qty} @ {t.entry:.2f}, stop {t.initial_stop:.2f}, "
            f"{goal}, risk Rs {risk:.0f}. Simulated, no order placed.")
    return sub, html_, text


def exit_email(t, row: dict, day_pnl: float, day_trades: int, capital: float):
    net, r = row["net_pnl"], row["r_multiple"]
    win = net > 0
    sub = f"{'✅' if win else '🔻'} Paper exit: {t.symbol} {rs(net, True)} ({r:+.2f}R)"
    body = _kpis([("Net P&L", rs(net, True), pnl_color(net)), ("R multiple", f"{r:+.2f}R", pnl_color(net)),
                  ("Day so far", rs(day_pnl, True), pnl_color(day_pnl))])
    fills = "".join(
        f"""<tr><td style="padding:7px 0;border-bottom:1px solid {LINE};font-size:13px;color:{MUTED};">{f.time:%H:%M}</td>
        <td style="padding:7px 0;border-bottom:1px solid {LINE};font-size:13px;">{html.escape(REASONS.get(f.reason, f.reason))}</td>
        <td style="padding:7px 0;border-bottom:1px solid {LINE};font-size:13px;text-align:right;">{f.qty:,} @ {px(f.price)}</td></tr>"""
        for f in t.fills)
    body += _h("Trade")
    body += _rows([
        ("Side", _side_badge(t.side), None),
        ("Entry", f"{t.qty:,} @ {px(t.entry)} · {t.entry_time:%H:%M}", None),
        ("Initial stop", px(t.initial_stop), RED),
        *_targets(t),
        ("Strategy", html.escape(t.setup), None),
        ("Average exit", px(row["avg_exit"]), None),
        ("Gross P&L", rs(row["gross_pnl"], True), pnl_color(row["gross_pnl"])),
        ("Charges + taxes", rs(-row["costs"]), MUTED),
    ])
    body += _h("Exits")
    body += f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{fills}</table>'
    body += f'<div style="margin-top:16px;font-size:13px;color:{MUTED};">Trade {day_trades} of the day · capital {rs(capital)}</div>'
    title = f"{t.symbol} · {'Win' if win else 'Loss'} {rs(net, True)}"
    html_ = _shell(title, f"{t.exit_time():%A, %d %b %Y · %H:%M} IST · {html.escape(' → '.join(REASONS.get(x, x).split(' (')[0] for x in str(row['exit_reason']).split('+')))}", body, pnl_color(net))
    text = (f"Paper exit {t.symbol} {t.side}: net Rs {net:+.0f} ({r:+.2f}R), exits {row['exit_reason']}, "
            f"day so far Rs {day_pnl:+.0f}. Simulated, no order placed.")
    return sub, html_, text


def summary_email(day, bias: str, watchlist, closed: pd.DataFrame, open_positions, halted: bool,
                  journal_stats: dict, capital: float, strategy: str = "orb"):
    n = 0 if closed is None else len(closed)
    net = 0.0 if not n else float(closed["net_pnl"].sum())
    wins = 0 if not n else int((closed["net_pnl"] > 0).sum())
    sub = f"📊 Paper trading summary {pd.Timestamp(day):%d %b}: {rs(net, True)} · {n} trade{'s' if n != 1 else ''}"
    body = _kpis([("Day P&L", rs(net, True), pnl_color(net)), ("Trades", str(n), INK),
                  ("Win rate", f"{wins / n * 100:.0f}%" if n else "–", INK),
                  ("Return", f"{net / capital * 100:+.2f}%", pnl_color(net))])
    body += _h("Trades")
    body += _trade_table(closed)
    if open_positions:
        body += _h("Still open")
        body += _rows([(f"{t.symbol} {t.side}", f"{t.remaining:,} @ {px(t.entry)} · stop {px(t.stop)}", None) for t in open_positions])
    body += _h("Today's setup")
    wl = ", ".join(f"{c.symbol} ({c.score})" for c in watchlist) or "none"
    body += _rows([("Strategy", html.escape(strategy), None), ("Market bias", bias, None), ("Watchlist (score)", html.escape(wl), None),
                   ("Daily limit hit", "Yes, stopped trading" if halted else "No", AMBER if halted else None)])
    s = journal_stats or {}
    if s.get("trades"):
        exp = s.get("expectancy_rs", 0)
        body += _h(f"All {html.escape(strategy)} paper trades so far ({s['trades']})")
        body += _kpis([("Win rate", f"{s['win_rate_pct']}%", INK), ("Avg R:R", f"{s['avg_reward_to_risk']}", INK),
                       ("Expectancy", rs(exp, True), pnl_color(exp)), ("Net", rs(s['total_net_pnl'], True), pnl_color(s['total_net_pnl']))])
        verdict = ("Expectancy is positive so far. Keep collecting trades before trusting it."
                   if exp > 0 else "Expectancy is negative so far. Review the rules before going live.")
        body += f'<div style="font-size:13px;color:{MUTED};margin-top:4px;">{verdict}</div>'
    title = f"Day summary · {rs(net, True)}"
    html_ = _shell(title, f"{pd.Timestamp(day):%A, %d %b %Y}", body, pnl_color(net) if n else INK)
    text = f"Paper trading {pd.Timestamp(day):%Y-%m-%d}: {n} trades ({strategy}), net Rs {net:+.0f}. Simulated, no orders placed."
    return sub, html_, text


# ---------------- sending ----------------
class Mailer:
    def __init__(self, preview_dir: str = "paper/emails", verbose: bool = True):
        load_env()
        e = os.environ
        self.host = e.get("SMTP_HOST", "smtp.gmail.com")
        self.port = int(e.get("SMTP_PORT", "587"))
        self.user = e.get("SMTP_USER", "")
        self.password = e.get("SMTP_PASSWORD", "")
        self.to = [x.strip() for x in e.get("EMAIL_TO", "").split(",") if x.strip()]
        self.sender = e.get("EMAIL_FROM") or self.user
        self.preview_dir = preview_dir
        self.verbose = verbose

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password and self.to)

    def save_preview(self, subject: str, html_: str) -> str:
        os.makedirs(self.preview_dir, exist_ok=True)
        safe = "".join(ch if ch.isalnum() else "_" for ch in subject.encode("ascii", "ignore").decode())[:60].strip("_")
        path = os.path.join(self.preview_dir, f"{datetime.now():%Y%m%d_%H%M%S}_{safe}.html")
        open(path, "w", encoding="utf-8").write(html_)
        return path

    def send(self, subject: str, html_: str, text: str) -> bool:
        path = self.save_preview(subject, html_)
        if not self.configured:
            if self.verbose:
                print(f"  email not configured; saved {path}")
            return False
        msg = MIMEMultipart("alternative")
        msg["Subject"], msg["From"], msg["To"] = subject, self.sender, ", ".join(self.to)
        msg.attach(MIMEText(text, "plain", "utf-8"))
        msg.attach(MIMEText(html_, "html", "utf-8"))
        try:
            ctx = ssl.create_default_context()
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=30) as s:
                    s.login(self.user, self.password)
                    s.sendmail(self.sender, self.to, msg.as_string())
            else:
                with smtplib.SMTP(self.host, self.port, timeout=30) as s:
                    s.starttls(context=ctx)
                    s.login(self.user, self.password)
                    s.sendmail(self.sender, self.to, msg.as_string())
            if self.verbose:
                print(f"  emailed: {subject}")
            return True
        except Exception as ex:   # never let email problems stop paper trading
            print(f"  email failed ({ex}); saved {path}")
            return False
