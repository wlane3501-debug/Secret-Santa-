from ai_trader.config import TraderConfig, crypto_config, stock_config


def test_stock_desk_uses_the_reworked_settings_and_crypto_is_unchanged():
    s = stock_config()
    assert s.risk.max_open_positions == 2 and s.strategy.entry_threshold == 0.45
    assert s.strategy.target_atr == s.strategy.stop_atr  # profit target = 1x the risk
    assert s.risk.min_reward_risk < 1.0  # or every 1R trade would be refused
    c, base = crypto_config(), TraderConfig()
    assert c.strategy.entry_threshold == base.strategy.entry_threshold and c.risk.max_open_positions == 3
