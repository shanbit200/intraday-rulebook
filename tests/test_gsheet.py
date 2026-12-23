"""Google Sheet push, against a fake Apps Script endpoint that answers through a redirect like the real one."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd

from intraday import gsheet

GOT = []


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        GOT.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(302); self.send_header("Location", "/echo"); self.end_headers()

    def do_GET(self):
        ok = GOT[-1]["secret"] == "s3"
        out = json.dumps({"ok": ok, "error": "bad secret"}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_push_day(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("GSHEET_URL", f"http://127.0.0.1:{srv.server_port}/exec")
    monkeypatch.setenv("GSHEET_SECRET", "s3")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1"); monkeypatch.setenv("no_proxy", "127.0.0.1")
    trades = pd.DataFrame([
        {"symbol": "INFY", "side": "BUY", "entry_time": pd.Timestamp("2026-12-08 09:40"), "entry": 1151.0,
         "initial_stop": 1141.7, "qty": 107, "exit_reason": "stop", "gross_pnl": -1022.8, "costs": 90.3,
         "net_pnl": -1113.1, "r_multiple": -1.1},
        {"symbol": "SBIN", "side": "SELL", "entry_time": pd.Timestamp("2026-12-08 10:05"), "entry": 800.0,
         "initial_stop": 805.0, "qty": 200, "exit_reason": "T2", "gross_pnl": 2500.0, "costs": 110.0,
         "net_pnl": 2390.0, "r_multiple": float("nan")}])
    p = gsheet.day_payload("2026-12-08", "Traded", "BULLISH", [], trades, journal=trades, capital=100000)
    assert gsheet.push(p, verbose=False)
    sent = GOT[-1]
    assert sent["day"]["date"] == "2026-12-08" and sent["day"]["trades"] == 2 and sent["day"]["wins"] == 1
    assert sent["day"]["net_pnl"] == 1276.9 and sent["day"]["total_trades"] == 2
    assert sent["trades"][0]["entry_time"] == "2026-12-08 09:40" and sent["trades"][1]["r_multiple"] == ""
    monkeypatch.setenv("GSHEET_SECRET", "wrong")
    assert not gsheet.push(p, verbose=False)                 # failure is reported, not raised
    srv.shutdown()


def test_not_configured(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path); monkeypatch.delenv("GSHEET_URL", raising=False)
    assert not gsheet.configured() and not gsheet.push({"day": {}, "trades": []})


def test_backfill_asks_the_sheet_to_keep_what_the_journal_lacks(monkeypatch):
    import sync_sheet
    pushed = []
    monkeypatch.setattr(gsheet, "configured", lambda: True)
    monkeypatch.setattr(gsheet, "push", pushed.append)
    monkeypatch.setattr(sync_sheet.store, "read_journal", lambda: pd.DataFrame([
        {"symbol": "INFY", "side": "BUY", "entry_time": "2026-12-08 09:40", "gross_pnl": 5.0, "costs": 1.0,
         "net_pnl": 4.0, "r_multiple": 0.1}]))
    monkeypatch.setattr("sys.argv", ["sync_sheet.py"])
    sync_sheet.main()
    assert {"bias", "watchlist", "status"} <= set(pushed[0]["keep"]) <= set(pushed[0]["day"])
    assert "net_pnl" not in pushed[0]["keep"]
