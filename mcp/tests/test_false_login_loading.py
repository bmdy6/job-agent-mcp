"""Cold SPA loads must not masquerade as expired authentication."""
import json
import subprocess
from unittest.mock import Mock

import pytest

from job_agent.browser.base import BrowserError, FakeSpace, PageTimeout, RiskControl
from job_agent.platforms.nowcoder import pages
from job_agent.platforms.nowcoder.replies import ReplySource
from job_agent.platforms.session import SESSION_JS, check_session


def project(script, *, hydrate=3, signal='vue', complete=True, text='x' * 40):
    setup = '''
let ticks=0;
const setTimeout=(fn,ms)=>{if(ms!==250)throw Error('interval');ticks++;fn();};
const location={href:'https://www.nowcoder.com/jobs/school/jobs',hostname:'www.nowcoder.com',pathname:'/jobs/school/jobs'};
const document={readyState:COMPLETE?'complete':'loading',body:{innerText:TEXT},
 querySelectorAll:()=>[],querySelector:s=>{
 if(ticks<HYDRATE)return null;
 if(s==='.js-nowcoder-header'&&SIGNAL==='vue')return {__vue__:{userInfo:{isLogin:true}}};
 if(s.includes('/users/notice/privateChat')&&SIGNAL==='link')return {};
 return null;
 }};
'''.replace('COMPLETE', json.dumps(complete)).replace('TEXT', json.dumps(text)).replace('HYDRATE', str(hydrate)).replace('SIGNAL', json.dumps(signal))
    expression = script if script.startswith('(async') else '(' + script + ')()'
    output = subprocess.check_output(['node', '-e', setup + '(async()=>{const state=await ' + expression + ';console.log(JSON.stringify({state,ticks}));})();'], text=True, timeout=5)
    return json.loads(output)


@pytest.mark.parametrize('signal', ['vue', 'link'])
def test_nowcoder_waits_for_positive_login_evidence(signal):
    result = project(pages.READY_GUARD_JS, signal=signal)
    assert result['state']['logged_in'] is True
    assert result['ticks'] == 3
    page = Mock()
    page.evaluate.side_effect = [result['state'], {'status': 200, 'code': 0, 'data': {'datas': [], 'totalCount': 0, 'totalPage': 0}}]
    assert ReplySource().fetch(FakeSpace('test', pages=[page])) == []
    assert page.evaluate.call_args_list[0].args == (pages.READY_GUARD_JS,)
    page.close.assert_called_once()


def test_nowcoder_guard_remains_synchronous():
    assert project(pages.GUARD_JS, hydrate=0)['state']['logged_in'] is True
    result = project(pages.READY_GUARD_JS, hydrate=100, complete=False, text='')
    assert result['ticks'] == 32
    assert result['state']['ready'] is False


@pytest.mark.parametrize('extra,error', [({'ready': False}, PageTimeout), ({'ready': True}, pages.LoginRequired), ({}, pages.LoginRequired), ({'ready': False, 'login': True}, pages.LoginRequired), ({'ready': False, 'risk': True}, RiskControl)])
def test_nowcoder_unconfirmed_login(extra, error):
    page = Mock()
    page.evaluate.return_value = {'logged_in': False, 'login': False, 'risk': False, **extra}
    with pytest.raises(error):
        ReplySource().fetch(FakeSpace('test', pages=[page]))
    assert page.evaluate.call_count == 1
    page.close.assert_called_once()


@pytest.mark.parametrize('code,retries', [('browser_evaluate_page_operation', 2), ('browser_error', 1)])
def test_nowcoder_retries_only_redirect_evaluation_once(code, retries):
    page = Mock()
    error = BrowserError('redirect')
    error.code = code
    page.evaluate.side_effect = error
    with pytest.raises(BrowserError):
        ReplySource().fetch(FakeSpace('test', pages=[page]))
    assert page.evaluate.call_count == retries
    page.close.assert_called_once()


@pytest.mark.parametrize('extra,reason', [({'loading': True}, 'page_timeout'), ({'loading': False}, 'login_required'), ({}, 'login_required'), ({'loading': True, 'login': True}, 'login_required'), ({'loading': True, 'risk': True}, 'risk_control')])
def test_session_loading_is_timeout_without_positive_login(extra, reason):
    page = Mock()
    page.evaluate.return_value = {'logged_in': False, 'login': False, 'risk': False, 'expected_host': True, **extra}
    browser = Mock()
    browser.space.return_value.new_page.return_value = page
    result = check_session(browser, 'boss')
    assert result.reason == reason
    assert result.ok is False
    assert result.logged_in is False
    page.close.assert_called_once()


@pytest.mark.parametrize('complete,text,loading', [(False, 'x' * 40, True), (True, '', True), (True, 'x' * 40, False)])
def test_session_poll_budget_and_loading_projection(complete, text, loading):
    script = SESSION_JS.replace('PLATFORM', '"boss"').replace('HOSTS', '["www.nowcoder.com"]').replace('SESSION_PROJECTION', '')
    result = project(script, complete=complete, text=text)
    assert result['ticks'] == 48
    assert result['state']['loading'] is loading
    script = script.replace('let logged_in=false', 'let logged_in=true')
    assert project(script)['ticks'] == 0
