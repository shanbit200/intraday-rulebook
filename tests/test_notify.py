import pandas as pd

from intraday import Config
from intraday.journal import Journal, summary_stats
from intraday.manager import Fill, Trade
from intraday.notify import Mailer, entry_email, exit_email, rs, summary_email


def test_rupee_format():
    assert rs(123456) == "₹1,23,456" and rs(-1500) == "-₹1,500" and rs(250, True) == "+₹250"


def test_emails_render_and_save(tmp_path, monkeypatch):
    for k in ("SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)                   # no .env here
    cfg = Config()
    t = Trade("SBIN", "BUY", pd.Timestamp("2026-11-27 10:00"), entry=800, stop=796, qty=250, t1=806, t2=810)
    t.fills, t.remaining, t.t1_hit = [Fill(pd.Timestamp("2026-11-27 10:30"), 125, 806, "T1"),
                                      Fill(pd.Timestamp("2026-11-27 11:00"), 125, 810, "T2")], 0, True
    j = Journal(cfg); j.log(t); df = j.to_frame()
    for sub, html_, text in (entry_email(t, "BULLISH", 1e5),
                             exit_email(t, df.iloc[0].to_dict(), df.iloc[0]["net_pnl"], 1, 1e5),
                             summary_email("2026-11-27", "BULLISH", [], df, [], False, summary_stats(df, 1e5), 1e5)):
        assert "SBIN" in html_ and "No order was placed" in html_ and sub
    m = Mailer(preview_dir=str(tmp_path / "e"))
    assert not m.configured and m.send("x", "<b>x</b>", "x") is False
    assert len(list((tmp_path / "e").iterdir())) == 1
