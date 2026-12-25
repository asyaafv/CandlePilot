"""Non-configurable asset policy. Models and dashboard settings cannot override it.

Only explicitly approved instruments may reach the brokerage. Bitcoin holdings
are outside this agent's authority, including during shutdown or liquidation.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
import unicodedata

# A positive allowlist also excludes unknown Bitcoin funds and derivatives,
# rather than depending on an inevitably incomplete list of Bitcoin tickers.
APPROVED_INSTRUMENTS = frozenset({('EQUITY', 'SPY'), ('EQUITY', 'QQQ'), ('EQUITY', 'IWM'),
                                  ('CRYPTO', 'ETHUSD'), ('CRYPTO', 'SOLUSD')})
ASSET_FIELDS = frozenset({
    'symbol', 'ticker', 'underlying_symbol', 'underlying', 'base_currency',
    'quote_currency', 'settlement_currency', 'settlement_asset', 'base_asset', 'quote_asset', 'asset', 'coin',
    'instrument_name', 'display_name', 'contract_symbol',
})


class AssetPolicyError(ValueError):
    pass


def canonical(value):
    if not isinstance(value, str) or not value.strip():
        raise AssetPolicyError('An explicit instrument identifier is required')
    normalized = unicodedata.normalize('NFKC', value).upper()
    return re.sub(r'[^A-Z0-9]', '', normalized)


def bitcoin_related(value):
    name = canonical(value)
    # Includes BTCUSD, BTC/USDT, XBT futures, WBTC, cbBTC, and names containing
    # Bitcoin. Anything not approved is independently rejected below.
    return 'BITCOIN' in name or 'BTC' in name or 'XBT' in name


def assert_instrument_allowed(symbol, instrument_type):
    if bitcoin_related(symbol):
        raise AssetPolicyError('Bitcoin-related activity is prohibited. Existing Bitcoin must remain untouched.')
    pair = (canonical(instrument_type), canonical(symbol))
    if pair not in APPROVED_INSTRUMENTS:
        raise AssetPolicyError('Instrument is not explicitly approved for this version; activity blocked')


def inspect_asset_fields(value):
    """Check nested legs and metadata before validating the executable order."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).lower() in ASSET_FIELDS and isinstance(item, str) and item.strip() and bitcoin_related(item):
                raise AssetPolicyError('Bitcoin-related order or underlying is prohibited')
            inspect_asset_fields(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            inspect_asset_fields(item)


def assert_order_allowed(order):
    if not isinstance(order, Mapping):
        raise AssetPolicyError('Expected an explicit order object')
    inspect_asset_fields(order)
    assert_instrument_allowed(order.get('symbol'), order.get('instrument_type'))
    if order.get('side') not in ('BUY', 'SELL'):
        raise AssetPolicyError('Unsupported order side')
    # No opaque combos or arbitrary derivatives can hide extra exposure.
    if order.get('combo_type', 'NORMAL') != 'NORMAL' or order.get('legs'):
        raise AssetPolicyError('Complex orders are not approved in this version')


def guarded_place_orders(order_api, account_id, orders):
    """Validate the entire batch before making any mutating broker call."""
    if not isinstance(orders, list) or not orders:
        raise AssetPolicyError('Expected a nonempty explicit order list')
    for order in orders:
        assert_order_allowed(order)
    return order_api.place_order(account_id, orders)


def agent_owned_positions(positions):
    """Risk valuation input: exclude pre-existing holdings, especially Bitcoin.

    Ownership must come from the agent's reconciled fill ledger, never from
    a model decision or account-level balances. This helper does not value or
    trade the excluded positions.
    """
    result = []
    for position in positions:
        if not isinstance(position, Mapping) or position.get('agent_owned') is not True:
            continue
        assert_instrument_allowed(position.get('symbol'), position.get('instrument_type'))
        result.append(position)
    return result
