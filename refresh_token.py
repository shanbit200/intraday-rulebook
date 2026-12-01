"""Refresh the Dhan access token in .env (renew, or TOTP login if set up).

  python3 refresh_token.py            # refresh if the token is older than 11 hours
  python3 refresh_token.py --force    # refresh now

install_schedule.sh runs this every day at 8:30 AM and 8:30 PM, and before each
paper-trading day. If it fails, you get an email telling you what to do.
"""
import argparse
import sys
from datetime import datetime

from intraday.dhan import DhanError
from intraday.dhan_auth import refresh
from intraday.store import using_db
from intraday.notify import Mailer, _shell, MUTED


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--min-age", type=float, default=11.0, help="hours")
    a = ap.parse_args()
    try:
        msg = refresh(a.min_age, a.force)
        print(f"{datetime.now():%Y-%m-%d %H:%M} Dhan: {msg}")
    except DhanError as e:
        print(f"{datetime.now():%Y-%m-%d %H:%M} Dhan token refresh FAILED: {e}")
        body = (f'<p style="font-size:15px;line-height:1.5;">The automatic Dhan token refresh failed, so '
                f'tomorrow\'s paper trading will not start until this is fixed.</p>'
                f'<p style="font-size:13px;color:{MUTED};">{e}</p>'
                f'<p style="font-size:15px;line-height:1.5;"><b>Fix:</b> generate a new token at web.dhan.co → '
                + (f'My Profile → Access DhanHQ APIs, then run '
                   f'<code>heroku config:set DHAN_ACCESS_TOKEN=&lt;new token&gt;</code> and '
                   f'<code>heroku run python refresh_token.py --force</code>.</p>' if using_db() else
                   f'My Profile → Access DhanHQ APIs, paste it into <code>.env</code> as DHAN_ACCESS_TOKEN, '
                   f'then run <code>python3 refresh_token.py --force</code>.</p>'))
        Mailer(preview_dir="paper/emails").send("⚠️ Dhan token refresh failed",
                                                _shell("Dhan token needs attention", f"{datetime.now():%d %b %Y %H:%M}", body, "#d93025"),
                                                f"Dhan token refresh failed: {e}. Set a new DHAN_ACCESS_TOKEN.")
        sys.exit(1)


if __name__ == "__main__":
    main()
