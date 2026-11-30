"""Property-style agreement: 500 seeded synthetic states, Python vs Rust.

Corpus is generated at test time (fixed seed, never committed). On the
first divergence the test fails with the seed, the case index, and the
full case JSON so the case can be hand-shrunk into a minimal reproducer.
Set CYCLE_STATES_SEED to re-run one seed; the summary line always prints
the agreement rate and the action histogram.
"""

import collections
import json
import os

import pytest

import cycle_intents
import cycle_states

SEED = int(os.environ.get("CYCLE_STATES_SEED", "20261130"))
N_CASES = int(os.environ.get("CYCLE_STATES_N", "500"))


@pytest.mark.asyncio
async def test_generated_states_agree(tmp_path):
    histogram = collections.Counter()
    agreed = 0
    for index, (snapshots, market) in enumerate(
            cycle_states.generate_suite(SEED, N_CASES)):
        python = await cycle_intents.python_intents(snapshots, market)
        rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
        for intent in python:
            histogram[intent["action"]] += 1
        problems = cycle_intents.compare(python, rust)
        if problems:
            pytest.fail(
                f"seed={SEED} case={index} diverged:\n"
                f"problems={problems}\n"
                f"snapshots={json.dumps(snapshots)}\n"
                f"market={json.dumps(market)}\n"
                f"python={json.dumps(python)}\n"
                f"rust={json.dumps(rust)}")
        agreed += 1
    rate = agreed / N_CASES
    print(f"\nseed={SEED} agreement {agreed}/{N_CASES} ({rate:.1%}) "
          f"actions={dict(sorted(histogram.items()))}")
    assert agreed == N_CASES, f"seed={SEED} only {agreed}/{N_CASES} agreed"
