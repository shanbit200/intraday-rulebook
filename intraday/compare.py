"""Run every strategy on the same data and put the results side by side."""
from typing import Dict, Optional, Tuple

import pandas as pd

from .backtest import Backtester, BacktestResult
from .journal import summary_stats
from .strategies import STRATEGIES, strategy_config

EARLY = 0.7          # share of the trading days in the "early" part


def compare(bt: Backtester, start: Optional[str] = None, end: Optional[str] = None,
            **overrides) -> Tuple[pd.DataFrame, Dict[str, BacktestResult]]:
    """`overrides` are Config fields applied to every strategy, e.g. capital=200_000."""
    results, rows = {}, []
    for name in STRATEGIES:
        cfg = strategy_config(name, **overrides)
        res = results[name] = bt.with_config(cfg).run(start=start, end=end)
        t, days = res.trades, sorted(res.days["date"]) if not res.days.empty else []
        s = res.stats
        row = {"strategy": name, "trades": s["trades"], "win_rate_pct": s.get("win_rate_pct"),
               "expectancy_rs": s.get("expectancy_rs"), "net_pnl": s.get("total_net_pnl", 0.0),
               "max_drawdown_rs": s.get("max_drawdown_rs", 0.0)}
        split = days[int(len(days) * EARLY)] if days else None      # first day of the late part
        for part, g in (("early", t[t["date"] < split]), ("late", t[t["date"] >= split])) if days else ():
            p = summary_stats(g)
            row[f"{part}_trades"], row[f"{part}_expectancy_rs"] = p["trades"], p.get("expectancy_rs")
        rows.append(row)
    return pd.DataFrame(rows), results


def compare_report(table: pd.DataFrame) -> str:
    return "\n".join([
        "=== Strategy comparison ===", table.to_string(index=False, na_rep="-"), "",
        "early = first 70% of the days, late = last 30%. expectancy_rs = average result per trade after costs.",
        "Be wary of a strategy that does well in only one part, or on few trades: that is often luck."])
