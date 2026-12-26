"""The six "start aids" (2026-12-23). Each one = services/NAME.py + web/routes/NAME.py + cli_ext/NAME.py
+ templates/NAME*.html + tests/test_NAME.py. Listed here once; the app and the CLI loop over the list."""

from __future__ import annotations

from importlib import import_module

FEATURES = ["earned", "prove", "avoid", "warroom", "debrief", "quant"]


def routers() -> list:
    return [import_module(f"planner.web.routes.{n}").router for n in FEATURES]


def cli(name: str):
    return import_module(f"planner.cli_ext.{name}")
