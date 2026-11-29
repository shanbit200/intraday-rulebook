"""Phase 6 (Step 18): trade journal and review statistics."""
from typing import Iterable, List

import numpy as np
import pandas as pd

from .config import Config
from .manager import Trade

COLUMNS = ["date", "symbol", "setup", "side", "score", "entry_time", "entry", "initial_stop", "qty",
           "exit_time", "avg_exit", "exit_reason", "t1_hit", "gross_pnl", "costs", "net_pnl",
           "r_multiple", "rules_followed", "notes"]


class Journal:
    def __init__(self, cfg: Config = Config()):
        self.cfg = cfg
        self.rows: List[dict] = []
        self.trades: List[Trade] = []          # the Trade objects behind the rows (fills, targets)

    def log(self, t: Trade) -> None:
        cfg = self.cfg
        self.trades.append(t)
        self.rows.append({
            "date": t.entry_time.date(),
            "symbol": t.symbol, "setup": t.setup, "side": t.side, "score": t.score,
            "entry_time": t.entry_time, "entry": round(t.entry, 2),
            "initial_stop": round(t.initial_stop, 2), "qty": t.qty,
            "exit_time": t.exit_time(), "avg_exit": round(t.avg_exit(), 2),
            "exit_reason": t.exit_reason(), "t1_hit": t.t1_hit,
            "gross_pnl": round(t.gross_pnl(), 2), "costs": round(t.costs(cfg), 2),
            "net_pnl": round(t.net_pnl(cfg), 2), "r_multiple": round(t.r_multiple(cfg), 3),
            "rules_followed": t.rules_followed, "notes": t.notes,
        })

    def log_manual(self, **row) -> None:
        """For live/paper trading: journal.log_manual(symbol=..., side=..., entry=..., ...)."""
        self.rows.append({c: row.get(c) for c in COLUMNS})

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=COLUMNS)

    def save(self, path: str) -> None:
        self.to_frame().to_csv(path, index=False)

    @classmethod
    def load(cls, path: str, cfg: Config = Config()) -> "Journal":
        j = cls(cfg)
        j.rows = pd.read_csv(path, parse_dates=["entry_time", "exit_time"]).to_dict("records")
        return j


def summary_stats(df: pd.DataFrame, capital: float = None) -> dict:
    """Win rate, average reward-to-risk, expectancy, profit factor, drawdown."""
    if df is None or df.empty:
        return {"trades": 0}
    pnl = df["net_pnl"].astype(float)
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    win_rate = len(wins) / len(pnl)
    avg_win = wins.mean() if len(wins) else 0.0
    avg_loss = -losses.mean() if len(losses) else 0.0
    expectancy = win_rate * avg_win - (1 - win_rate) * avg_loss        # the method's formula
    equity = pnl.cumsum()
    dd = (equity - equity.cummax()).min()
    out = {
        "trades": int(len(pnl)),
        "win_rate_pct": round(win_rate * 100, 1),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "avg_reward_to_risk": round(avg_win / avg_loss, 2) if avg_loss else np.inf,
        "expectancy_rs": round(expectancy, 2),
        "expectancy_r": round(df["r_multiple"].astype(float).mean(), 3) if "r_multiple" in df else None,
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else np.inf,
        "total_net_pnl": round(pnl.sum(), 2),
        "total_costs": round(df["costs"].astype(float).sum(), 2) if "costs" in df else None,
        "max_drawdown_rs": round(dd, 2),
        "long_trades": int((df["side"] == "BUY").sum()),
        "short_trades": int((df["side"] == "SELL").sum()),
        "worth_continuing": bool(expectancy > 0),
    }
    if capital:
        out["return_pct"] = round(pnl.sum() / capital * 100, 2)
        out["max_drawdown_pct"] = round(dd / capital * 100, 2)
    return out


def weekly_stats(df: pd.DataFrame) -> pd.DataFrame:
    """Step 18: win rate, avg R:R and expectancy for each week."""
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.copy()
    d["week"] = pd.to_datetime(d["date"]).dt.to_period("W-FRI").astype(str)
    rows = []
    for wk, g in d.groupby("week"):
        s = summary_stats(g)
        rows.append({"week": wk, "trades": s["trades"], "win_rate_pct": s["win_rate_pct"],
                     "avg_reward_to_risk": s["avg_reward_to_risk"], "expectancy_rs": s["expectancy_rs"],
                     "net_pnl": s["total_net_pnl"]})
    return pd.DataFrame(rows)


def breakdown(df: pd.DataFrame, by: str) -> pd.DataFrame:
    """Stats grouped by a column, e.g. breakdown(df, 'exit_reason') or 'side'."""
    if df is None or df.empty:
        return pd.DataFrame()
    rows = []
    for k, g in df.groupby(by):
        s = summary_stats(g)
        rows.append({by: k, "trades": s["trades"], "win_rate_pct": s["win_rate_pct"],
                     "expectancy_rs": s["expectancy_rs"], "net_pnl": s["total_net_pnl"]})
    return pd.DataFrame(rows).sort_values("trades", ascending=False)
