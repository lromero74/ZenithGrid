"""Freshness guard for the generated Rust strategy catalogs (finding R-6).

bot_strategy_data.json and template_strategy_defaults.json are generated
from the Python strategy registry by scripts/gen_bot_strategy_data.py; this
test fails whenever a Python strategy default, parameter definition, or risk
preset changes without regenerating them.
"""
import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "gen_bot_strategy_data", REPO_ROOT / "scripts" / "gen_bot_strategy_data.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


def test_bot_strategy_data_json_is_fresh():
    payloads = gen.build_payloads()
    assert payloads[gen.BOTS_PATH] == gen.BOTS_PATH.read_text()


def test_template_strategy_defaults_json_is_fresh():
    payloads = gen.build_payloads()
    assert payloads[gen.TEMPLATE_PATH] == gen.TEMPLATE_PATH.read_text()


def test_catalogs_cover_every_registered_strategy():
    bots = json.loads(gen.BOTS_PATH.read_text())
    registered = set(gen.StrategyRegistry._strategies)
    assert set(bots["defaults"]) == registered
    assert set(bots["parameters"]) == registered
    template = json.loads(gen.TEMPLATE_PATH.read_text())
    assert set(template) == {sid for sid, cfg in bots["defaults"].items() if cfg}


def test_parameters_carry_only_the_served_fields():
    bots = json.loads(gen.BOTS_PATH.read_text())
    for params in bots["parameters"].values():
        for param in params:
            assert sorted(param) == sorted(gen.PARAMETER_FIELDS)
