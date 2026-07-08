"""
Tests for backend/app/trading_engine/soft_ceiling_config.py

is_soft_ceiling_enabled is called on every buy/sell cycle to decide
whether to apply the soft ceiling deal clamp. It reads from both a
first-class column and a legacy strategy_config key.
"""


from unittest.mock import Mock

from app.trading_engine.soft_ceiling_config import is_soft_ceiling_enabled


class TestIsSoftCeilingEnabled:
    def test_column_true(self):
        bot = Mock()
        bot.enable_soft_ceiling = True
        bot.strategy_config = {}
        assert is_soft_ceiling_enabled(bot) is True

    def test_column_false(self):
        bot = Mock()
        bot.enable_soft_ceiling = False
        bot.strategy_config = {}
        assert is_soft_ceiling_enabled(bot) is False

    def test_falls_back_to_strategy_config(self):
        """Legacy bots store the flag in strategy_config, not a column."""
        bot = Mock()
        bot.enable_soft_ceiling = None
        bot.strategy_config = {"enable_soft_ceiling": True}
        assert is_soft_ceiling_enabled(bot) is True

    def test_strategy_config_false(self):
        bot = Mock()
        bot.enable_soft_ceiling = None
        bot.strategy_config = {"enable_soft_ceiling": False}
        assert is_soft_ceiling_enabled(bot) is False

    def test_both_absent_defaults_false(self):
        bot = Mock()
        bot.enable_soft_ceiling = None
        bot.strategy_config = {}
        assert is_soft_ceiling_enabled(bot) is False

    def test_column_wins_over_strategy_config(self):
        """When both are present, the column takes precedence."""
        bot = Mock()
        bot.enable_soft_ceiling = True
        bot.strategy_config = {"enable_soft_ceiling": False}
        assert is_soft_ceiling_enabled(bot) is True

    def test_strategy_config_none(self):
        """Bot with no strategy_config at all."""
        bot = Mock()
        bot.enable_soft_ceiling = None
        bot.strategy_config = None
        assert is_soft_ceiling_enabled(bot) is False

    def test_mock_column_treated_as_none(self):
        """When the column is a Mock (test fixtures), fall back to strategy_config."""
        bot = Mock()
        bot.enable_soft_ceiling = Mock()  # Mock objects are not real bool values
        bot.strategy_config = {"enable_soft_ceiling": True}
        assert is_soft_ceiling_enabled(bot) is True
