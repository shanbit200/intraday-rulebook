"""Selectable strategies. To add one: write a Strategy subclass in this folder and list it in ALL."""
import argparse

from ..config import Config
from .base import Signal, Snapshot, Strategy
from .orb import OpeningRangeBreakout
from .prev_day_breakout import PrevDayBreakout
from .vwap_pullback import VwapPullback
from .vwap_reversion import VwapReversion

ALL = [OpeningRangeBreakout(), VwapPullback(), PrevDayBreakout(), VwapReversion()]
STRATEGIES = {s.name: s for s in ALL}
DEFAULT = "orb"


def get_strategy(name: str) -> Strategy:
    if name not in STRATEGIES:
        raise ValueError(f"unknown strategy {name!r}; choose from: {', '.join(STRATEGIES)}")
    return STRATEGIES[name]


def strategy_config(name: str = DEFAULT, **overrides) -> Config:
    """Config for a strategy: the defaults, then the strategy's settings, then your overrides."""
    return Config(**{**get_strategy(name).settings, **overrides, "strategy": name})


class ListStrategies(argparse.Action):
    """--list-strategies: print them and exit."""

    def __init__(self, option_strings, dest, **kw):
        super().__init__(option_strings, dest, nargs=0, help="show the strategies and exit")

    def __call__(self, parser, *a):
        for s in ALL:
            print(f"{s.name:<18} {s.description}{' (default)' if s.name == DEFAULT else ''}")
        parser.exit()
