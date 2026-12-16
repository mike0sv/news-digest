from copy import deepcopy
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from digest.markets import collect_market, market_article
from digest.feeds import collect

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
SOURCE = {'id':'market','name':'Market','url':'https://finance.yahoo.com/markets/',
          'group':'markets','type':'market','instruments':[{'symbol':'NVDA','name':'Nvidia','threshold_pct':5}]}


def chart(closes=(100, 94, 70), adjusted=None):
    stamps = [int(datetime(2026,12,day,14,30,tzinfo=timezone.utc).timestamp()) for day in (14,15,16)]
    return {'chart':{'result':[{'meta':{'currency':'USD','exchangeTimezoneName':'America/New_York'},
           'timestamp':stamps,'indicators':{'quote':[{'close':list(closes)}],
           'adjclose':[{'adjclose':list(adjusted or closes)}]}}], 'error':None}}


class MarketTests(unittest.TestCase):
    def test_live_intraday_bar_is_excluded_and_change_uses_two_completed_sessions(self):
        result = market_article(SOURCE, SOURCE['instruments'][0], chart(), NOW)
        self.assertEqual(result['session_date'], '2026-12-15')
        self.assertAlmostEqual(result['change_pct'], -6)
        self.assertIn('Closing price: 94.0000 USD', result['text'])
        self.assertNotIn('70.0000', result['text'])

    def test_quiet_market_returns_no_story(self):
        self.assertIsNone(market_article(SOURCE, SOURCE['instruments'][0], chart((100,99,70)), NOW))

    def test_split_adjustment_does_not_create_a_false_crash(self):
        self.assertIsNone(market_article(SOURCE, SOURCE['instruments'][0],
                         chart((100,50,45), (50,50,45)), NOW))

    def test_missing_completed_close_is_rejected(self):
        payload=chart();payload['chart']['result'][0]['indicators']['quote'][0]['close'][1]=None
        with self.assertRaises(ValueError):
            market_article(SOURCE, SOURCE['instruments'][0], payload, NOW)

    def test_unpublished_trailing_placeholder_uses_latest_available_dated_session(self):
        payload=chart((100,94,None))
        result=market_article(SOURCE,SOURCE['instruments'][0],payload,NOW.replace(hour=23))
        self.assertEqual(result['session_date'],'2026-12-15')
        self.assertAlmostEqual(result['change_pct'],-6)

    def test_empty_completed_history_is_a_failure_not_a_quiet_market(self):
        with self.assertRaises(ValueError):
            market_article(SOURCE,SOURCE['instruments'][0],chart((None,None,None)),NOW.replace(hour=23))

    def test_internal_missing_session_does_not_bridge_unrelated_prices(self):
        with self.assertRaises(ValueError):
            market_article(SOURCE,SOURCE['instruments'][0],chart((100,None,80)),NOW.replace(hour=23))

    def test_stale_prices_are_not_reported_as_new_market_events(self):
        self.assertIsNone(market_article(SOURCE, SOURCE['instruments'][0], chart(),
                          datetime(2027,1,1,tzinfo=timezone.utc)))

    def test_session_identity_stays_the_same_when_the_same_data_is_fetched_again(self):
        first=market_article(SOURCE, SOURCE['instruments'][0], chart(), NOW)
        later=market_article(SOURCE, SOURCE['instruments'][0], chart(), NOW.replace(hour=13))
        self.assertEqual(first['id'],later['id'])

    def test_quiet_success_is_healthy_but_total_data_failure_is_visible(self):
        with patch('digest.markets.http', return_value=json.dumps(chart((100,99,70)))):
            articles, health=collect([SOURCE], NOW)
        self.assertEqual(articles, [])
        self.assertTrue(health[0]['ok'])
        with patch('digest.markets.http', side_effect=RuntimeError('unavailable')):
            articles, health=collect([SOURCE], NOW)
        self.assertEqual(articles, [])
        self.assertFalse(health[0]['ok'])

    def test_symbol_and_request_bounds_are_enforced_before_network_access(self):
        invalid=deepcopy(SOURCE);invalid['instruments'][0]['symbol']='invalid/path'
        with patch('digest.markets.http') as fetch, self.assertRaises(ValueError):
            collect_market(invalid,NOW)
        fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
