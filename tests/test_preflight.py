import io
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preflight


class PreflightTests(unittest.TestCase):
    def test_masks_ids_and_drops_other_response_fields(self):
        reader = MagicMock()
        reader.return_value.status_code = 200
        reader.return_value.json.return_value = [dict(account_id='abcdef1234',account_type='CASH',account_class='INDIVIDUAL_CASH',user_id='private-user')]
        result = preflight.check_accounts(reader)
        self.assertEqual(result, [dict(account_id='****1234',account_type='CASH',account_class='INDIVIDUAL_CASH')])
        self.assertNotIn('private-user', str(result))

    def test_empty_account_list_does_not_report_success(self):
        reader = MagicMock()
        reader.return_value.status_code = 200
        reader.return_value.json.return_value = []
        with self.assertRaisesRegex(ValueError, 'No accessible'):preflight.check_accounts(reader)

    def test_sandbox_credentials_do_not_fall_back_into_production(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(preflight,'ROOT',Path(d)), patch.dict(os.environ,{'WEBULL_APP_KEY':'paper-key','WEBULL_APP_SECRET':'paper-secret'},clear=True):
                with self.assertRaisesRegex(ValueError, 'WEBULL_LIVE_APP_KEY'):preflight.credentials('live')

    def test_live_file_is_separate_and_not_written(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'.env.live'
            content='WEBULL_LIVE_APP_KEY=example-key\nWEBULL_LIVE_APP_SECRET=example-secret\n'
            path.write_text(content)
            with patch.object(preflight,'ROOT',Path(d)), patch.dict(os.environ,{},clear=True):
                self.assertEqual(preflight.credentials('live'),('example-key','example-secret'))
                self.assertEqual(path.read_text(),content)

    def test_hidden_prompt_does_not_save_keys(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(preflight,'ROOT',Path(d)), patch.dict(os.environ,{},clear=True), patch('preflight.getpass.getpass',side_effect=['example-key','example-secret']):
                self.assertEqual(preflight.credentials('live',True),('example-key','example-secret'))
                self.assertEqual(list(Path(d).iterdir()),[])

    def test_raw_sdk_error_is_never_printed(self):
        output=io.StringIO()
        with patch('preflight.credentials',return_value=('example-key','example-secret')), patch('preflight.make_account_reader',side_effect=RuntimeError('secret-value')), patch('sys.stdout',output):
            self.assertEqual(preflight.main(['--environment','live']),1)
        self.assertNotIn('secret-value',output.getvalue())

    def test_http_body_is_not_exposed(self):
        reader=MagicMock()
        reader.return_value.status_code=401
        reader.return_value.text='secret-response'
        with self.assertRaises(ValueError) as ctx:preflight.check_accounts(reader)
        self.assertNotIn('secret-response',str(ctx.exception))

    def test_factory_uses_explicit_production_host_and_only_account_list(self):
        api=MagicMock()
        api_class=MagicMock(return_value=api)
        trade=MagicMock()
        trade_class=MagicMock(return_value=trade)
        client_module=types.ModuleType('webull.core.client')
        client_module.ApiClient=api_class
        trade_module=types.ModuleType('webull.trade.trade_client')
        trade_module.TradeClient=trade_class
        with tempfile.TemporaryDirectory() as d:
            with patch.object(preflight,'ROOT',Path(d)), patch.dict(sys.modules,{'webull.core.client':client_module,'webull.trade.trade_client':trade_module}):
                reader=preflight.make_account_reader('live','example-key','example-secret')
                self.assertIs(reader,trade.account_v2.get_account_list)
                api.add_endpoint.assert_called_once_with('us','api.webull.com')
                api.set_token_dir.assert_called_once_with(str(Path(d)/'conf'/'live'))
                trade.order_v3.place_order.assert_not_called()
                self.assertFalse(api_class.call_args.kwargs['auto_retry'])


if __name__=='__main__':
    unittest.main()
