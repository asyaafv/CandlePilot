"""Verify Webull account-list access locally. This utility cannot place orders."""
from __future__ import annotations

import argparse
import getpass
import logging
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
ENVIRONMENTS = {
    'live': ('api.webull.com', 'WEBULL_LIVE', '.env.live'),
    'paper': ('api.sandbox.webull.com', 'WEBULL', '.env'),
}


class CheckError(ValueError):
    """Only controlled, non-secret messages may be shown to the user."""


def credentials(environment, prompt=False):
    """Keep production credentials separate from the existing sandbox worker."""
    if environment not in ENVIRONMENTS:
        raise CheckError('Choose live or paper explicitly')
    _, prefix, filename = ENVIRONMENTS[environment]
    values = {}
    path = ROOT / filename
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                name, value = line.split('=', 1)
                values[name.strip()] = value.strip().strip('"').strip("'")
    result = []
    for suffix, label in (('APP_KEY', 'App Key'), ('APP_SECRET', 'App Secret')):
        name = prefix + '_' + suffix
        value = os.environ.get(name) or values.get(name)
        if not value and prompt:
            value = getpass.getpass(f'{environment.upper()} {label} (hidden; not saved): ').strip()
        if not value:
            raise CheckError(f'Missing {name}. Use --prompt or set it locally in {filename}.')
        result.append(value)
    return tuple(result)


def make_account_reader(environment, app_key, app_secret):
    """Expose only the SDK's account-list operation, not its trading operations."""
    if environment not in ENVIRONMENTS:
        raise CheckError('Unsupported environment')
    try:
        from webull.core.client import ApiClient
        from webull.trade.trade_client import TradeClient
    except ImportError:
        raise CheckError('Official SDK missing. Run install-webull.bat first.') from None
    # Silence SDK request/credential logging. Never print raw SDK exception bodies.
    null = logging.getLogger('candlepilot.preflight.silent')
    null.handlers = [logging.NullHandler()]
    null.propagate = False
    api = ApiClient(app_key, app_secret, 'us', connect_timeout=5, timeout=15,
                    auto_retry=False, verify=True, token_check_duration_seconds=120)
    api.add_endpoint('us', ENVIRONMENTS[environment][0])
    token_dir = ROOT / 'conf' / environment
    token_dir.mkdir(parents=True, exist_ok=True)
    api.set_token_dir(str(token_dir))
    api.set_logger(null)
    api._stream_logger_set = True
    # SDK initialization may request device/2FA approval in the Webull app.
    trade = TradeClient(api)
    return trade.account_v2.get_account_list


def check_accounts(reader, show_ids=False):
    response = reader()
    if response.status_code != 200:
        raise CheckError(f'Webull returned HTTP {response.status_code}. Verify key environment, approval, and permissions. Response body omitted.')
    accounts = response.json()
    if not isinstance(accounts, list) or not accounts:
        raise CheckError('No accessible accounts were returned. Check API approval and account access.')
    summaries = []
    for account in accounts:
        if not isinstance(account, dict) or not isinstance(account.get('account_id'), str) or not account['account_id']:
            raise CheckError('Unexpected Webull account response; no data exported.')
        account_id = account['account_id']
        masked = '****' + account_id[-4:] if len(account_id) > 4 else '****'
        # Only return fields needed for local setup; never serialize the raw response.
        summaries.append({
            'account_id': account_id if show_ids else masked,
            'account_type': str(account.get('account_type', 'unknown')),
            'account_class': str(account.get('account_class', 'unknown')),
        })
    return summaries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=sorted(ENVIRONMENTS), required=True)
    parser.add_argument('--prompt', action='store_true', help='Enter missing keys privately without saving them')
    parser.add_argument('--show-account-ids', action='store_true', help='Display full account IDs locally; do not share this output')
    args = parser.parse_args(argv)
    print(f'Webull {args.environment.upper()} connection check — ACCOUNT LIST ONLY', flush=True)
    print('No orders, transfers, or account changes are made.', flush=True)
    print('If requested, approve this connection in your Webull app.', flush=True)
    try:
        app_key, app_secret = credentials(args.environment, args.prompt)
        reader = make_account_reader(args.environment, app_key, app_secret)
        summaries = check_accounts(reader, args.show_account_ids)
    except (KeyboardInterrupt, EOFError):
        print('\nCanceled. No trades were submitted.')
        return 1
    except CheckError as error:
        print('Connection check failed: ' + str(error))
        return 1
    except Exception:
        print('Connection check failed. Check environment, permissions, device/2FA approval, and network. Raw SDK errors omitted to protect credentials.')
        return 1
    print('Connection successful. Accessible accounts:')
    for account in summaries:
        print(f"  {account['account_class']} | {account['account_type']} | {account['account_id']}")
    print('This verifies account-list access only, not trading permissions, market data, buying power, or profitability.')
    print('This check does not start trading. The separate live runner uses $100 capital / $40 trailing; see LIVE_GUIDE.md.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
