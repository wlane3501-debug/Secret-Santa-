"""Kalshi prediction-market bot: scan every open market, price what we can model, paper-bet the
best edges after fees, record the Bitcoin 15-minute windows, and learn from every settlement.

Paper only. It reads Kalshi's public market data (no account, no key) and never places an order.
"""
