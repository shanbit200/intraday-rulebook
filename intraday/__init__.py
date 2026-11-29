"""Intraday stock-picking strategy for NSE (opening-range breakout with VWAP/EMA/volume filters).

Educational code. It does not connect to a broker or place orders.
"""
from .config import Config
from .backtest import Backtester, BacktestResult
from .journal import Journal, summary_stats, weekly_stats
from .premarket import market_bias, build_candidate, build_watchlist, StockMeta

__all__ = ["Config", "Backtester", "BacktestResult", "Journal", "summary_stats", "weekly_stats",
           "market_bias", "build_candidate", "build_watchlist", "StockMeta"]
