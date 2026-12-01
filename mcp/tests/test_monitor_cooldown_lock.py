import time
import unittest
from unittest.mock import Mock, patch
import test_monitor
from test_monitor import Source
from job_agent.monitor import Monitor
from job_agent.engine.rate import RateDeferred
from job_agent.browser.platform_lock import platform_lock


class MonitorCooldownLockTests(unittest.TestCase):
    setUp=test_monitor.MonitorTests.setUp

    @patch('job_agent.config.monitor.in_hours', return_value=True)
    def test_cooldown_yields_without_failure_or_delaying_the_next_due_poll(self, _in_hours):
        previous=time.time()-600
        self.store.save_monitor_state({'boss':{'last_poll_at':previous,'count':2,'kind':'fetch'}})
        source=Source('boss')
        def reserve(platform,scope,policy,*,block=True):
            if block:raise AssertionError('Monitor must not wait while owning platform lock')
            raise RateDeferred('cooldown',retry_at=time.time()+180)
        limiter=Mock();limiter.acquire.side_effect=reserve
        monitor=Monitor(self.browser,[source],self.store,self.config,limiter=limiter)
        result=monitor.poll_once(scheduled=True)
        self.assertEqual(result['platforms']['boss']['status'],'cooldown')
        self.assertEqual(result['failed'],0)
        self.assertEqual(result['skipped'],1)
        self.assertEqual(source.calls,[])
        state=self.store.monitor_state()['boss']
        self.assertEqual(state['last_poll_at'],previous)
        self.assertEqual(state['count'],2)
        with platform_lock('boss'):pass
        self.sender.assert_not_called()
        limiter.acquire.side_effect=None
        monitor.poll_once(scheduled=True)
        self.assertEqual(len(source.calls),1)
