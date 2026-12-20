#!/usr/bin/env python3
"""TDD for zgctl deploy stale-tag guard: deploying a tag that is not the
newest release tag must refuse, unless --allow-stale is passed explicitly.

Stdlib unittest only.
"""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ZGCTL = Path(__file__).resolve().with_name("zgctl.py")
GRAPH = Path(__file__).resolve().with_name("services.toml")

spec = importlib.util.spec_from_file_location("zgctl_stale", ZGCTL)
assert spec and spec.loader
zgctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zgctl)  # type: ignore[union-attr]


class TagHost:
    """Fake host answering git tag queries with a fixed tag set."""

    def __init__(self, tags: list[str], channel: str | None = None) -> None:
        self.tags = tags
        self.channel = channel
        self.runs: list[list[str]] = []
        self._now = 1000.0

    def run(self, args, *, check: bool = True):
        argv = list(args)
        self.runs.append(argv)
        if argv[:2] == ["git", "fetch"]:
            return ""
        if argv[:2] == ["git", "show"]:
            if check and self.channel is None:
                raise zgctl.CommandFailed("show: no channel pointer")
            return self.channel
        if argv[:2] == ["git", "tag"]:
            if len(argv) == 3:  # --list or --list <pattern>: return all tags
                return "\n".join(self.tags) + "\n"
            if len(argv) == 4:  # --list <tag>: exact lookup
                return (argv[3] + "\n") if argv[3] in self.tags else ""
        if argv[:2] == ["git", "diff"]:
            return ""
        if argv[:2] == ["git", "describe"]:
            if check:
                raise zgctl.CommandFailed("describe: no exact tag")
            return None
        return ""

    def http_json(self, url: str):
        return None

    def sleep(self, seconds: float) -> None:
        self._now += seconds

    def now(self) -> float:
        return self._now


def load_graph():
    return zgctl.load_graph(GRAPH)


class TestNewestReleaseTag(unittest.TestCase):
    def test_picks_highest_semver_not_lexicographic(self):
        host = TagHost(["v3.63.9", "v3.63.27", "v3.63.100", "rust-0.9.87"])
        self.assertEqual(zgctl.newest_release_tag(host), "v3.63.100")

    def test_ignores_non_release_tags(self):
        host = TagHost(["rust-0.9.87", "frontend-1.2.3-rc.1"])
        self.assertIsNone(zgctl.newest_release_tag(host))


class TestDeployStaleGuard(unittest.TestCase):
    TAGS = ["v3.63.25", "v3.63.26", "v3.63.27"]

    def test_stale_tag_refused_with_baseline(self):
        graph = load_graph()
        host = TagHost(self.TAGS + ["v3.63.24"])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(zgctl.DeployError, "v3.63.27"):
                zgctl.deploy(graph, "v3.63.25", host, yes=False,
                             from_ref="v3.63.24",
                             state_path=Path(tmp) / "state.json")
            self.assertNotIn(["git", "checkout", "-q", "v3.63.25"], host.runs)

    def test_latest_tag_allowed(self):
        graph = load_graph()
        host = TagHost(self.TAGS)
        with tempfile.TemporaryDirectory() as tmp:
            report = zgctl.deploy(graph, "v3.63.27", host, yes=False,
                                  from_ref="v3.63.26",
                                  state_path=Path(tmp) / "state.json")
            self.assertIn("Dry run", "\n".join(report))

    def test_stale_tag_allowed_with_explicit_override(self):
        graph = load_graph()
        host = TagHost(self.TAGS)
        with tempfile.TemporaryDirectory() as tmp:
            report = zgctl.deploy(graph, "v3.63.25", host, yes=False,
                                  from_ref="v3.63.26",
                                  state_path=Path(tmp) / "state.json",
                                  allow_stale=True)
            text = "\n".join(report)
            self.assertIn("Dry run", text)
            self.assertIn("allow-stale", text.lower())


class TestDeployChannelGuard(unittest.TestCase):
    """With a stable-channel pointer, the guard's reference is the PROMOTED
    version, not the newest tag: the stable tag deploys freely while a
    newer tag is held, a newer tag deploys with a warning (pre-promotion
    verification), and only a tag below the channel is stale."""

    TAGS = ["v3.63.25", "v3.63.26", "v3.63.27"]
    CHANNEL = '{"app": "v3.63.26", "installer": "installer-v3.63.26"}'

    def test_channel_stable_tag_deploys_while_newer_tag_held(self):
        graph = load_graph()
        host = TagHost(self.TAGS, channel=self.CHANNEL)
        with tempfile.TemporaryDirectory() as tmp:
            report = zgctl.deploy(graph, "v3.63.26", host, yes=False,
                                  from_ref="v3.63.25",
                                  state_path=Path(tmp) / "state.json")
            self.assertIn("Dry run", "\n".join(report))

    def test_tag_above_channel_deploys_with_promotion_warning(self):
        graph = load_graph()
        host = TagHost(self.TAGS, channel=self.CHANNEL)
        with tempfile.TemporaryDirectory() as tmp:
            report = zgctl.deploy(graph, "v3.63.27", host, yes=False,
                                  from_ref="v3.63.26",
                                  state_path=Path(tmp) / "state.json")
            text = "\n".join(report)
            self.assertIn("Dry run", text)
            self.assertIn("stable channel", text)

    def test_tag_below_channel_refused(self):
        graph = load_graph()
        host = TagHost(self.TAGS, channel=self.CHANNEL)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(zgctl.DeployError, "v3.63.26"):
                zgctl.deploy(graph, "v3.63.25", host, yes=False,
                             from_ref="v3.63.25",
                             state_path=Path(tmp) / "state.json")

    def test_malformed_channel_falls_back_to_newest_tag(self):
        graph = load_graph()
        host = TagHost(self.TAGS, channel="not json")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(zgctl.DeployError, "v3.63.27"):
                zgctl.deploy(graph, "v3.63.25", host, yes=False,
                             from_ref="v3.63.24",
                             state_path=Path(tmp) / "state.json")


if __name__ == "__main__":
    unittest.main()
