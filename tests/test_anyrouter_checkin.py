import json
from collections import deque
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest

from checkin import BrowserFetchTransport, check_in_account, execute_check_in, run_check_in_requests
from utils.browser import BrowserLoginResult, is_logged_in, verify_browser_login
from utils.config import AccountConfig, AppConfig, load_accounts_config

if TYPE_CHECKING:
	from playwright.async_api import Page


@pytest.fixture
def config(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)
	return AppConfig.load_from_env()


def status(checked=False):
	return {'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': checked}}}


def mock_client(monkeypatch, responses):
	pending = deque(responses)
	requests = []

	def handle(request):
		requests.append(request)
		assert pending, f'Unexpected request: {request.method} {request.url.path}'
		return pending.popleft()

	client = httpx.Client(transport=httpx.MockTransport(handle))
	monkeypatch.setattr('checkin.httpx.Client', lambda **kwargs: client)
	return client, requests, pending


def test_anyrouter_defaults_and_override_inheritance(config, monkeypatch):
	provider = config.providers['anyrouter']
	assert (provider.login_path, provider.console_path) == ('/sign-in', '/profile')
	assert (provider.auth_mode, provider.sign_in_path) == ('bearer', '/api/user/checkin')
	assert config.providers['agentrouter'].auth_mode == 'session'
	assert config.providers['agentrouter'].sign_in_path is None
	monkeypatch.setenv('PROVIDERS', '{"anyrouter":{"domain":"https://anyrouter.example"}}')
	overridden = AppConfig.load_from_env().providers['anyrouter']
	assert overridden.domain == 'https://anyrouter.example'
	assert (overridden.login_path, overridden.console_path) == ('/sign-in', '/profile')
	assert (overridden.auth_mode, overridden.sign_in_path) == ('bearer', '/api/user/checkin')


@pytest.mark.parametrize('checked', [False, True])
def test_checkin_queries_today_before_submitting(monkeypatch, config, checked):
	responses = [httpx.Response(200, json=status(checked))]
	if not checked:
		responses.append(httpx.Response(200, json={'success': True, 'data': {'quota_awarded': 500000}}))
	client, requests, pending = mock_client(monkeypatch, responses)
	with client:
		assert execute_check_in(client, 'test', config.providers['anyrouter'], {'Authorization': 'Bearer test'})
	assert [r.method for r in requests] == (['GET'] if checked else ['GET', 'POST'])
	assert all(r.url.path == '/api/user/checkin' for r in requests)
	assert len(requests[0].url.params['month']) == 7
	assert not pending


@pytest.mark.parametrize('payload', [[], {'success': False}, {'success': True, 'data': {}}, None])
def test_invalid_status_does_not_submit(monkeypatch, config, payload):
	response = (
		httpx.Response(200, json=payload) if payload is not None else httpx.Response(200, text='<html>success</html>')
	)
	client, requests, _ = mock_client(monkeypatch, [response])
	with client:
		assert not execute_check_in(client, 'test', config.providers['anyrouter'], {})
	assert len(requests) == 1


@pytest.mark.parametrize(
	'post_response,final_status,expected',
	[
		(httpx.Response(400, json={'success': False, 'message': 'already checked in today'}), status(True), True),
		(httpx.Response(200, json={'success': False, 'code': 0}), status(False), False),
		(httpx.Response(200, text='unsuccessful'), None, False),
		(httpx.Response(401, json={'success': True}), None, False),
		(httpx.Response(403, json={'success': False, 'message': 'Turnstile required'}), None, False),
	],
)
def test_checkin_requires_explicit_success_or_verified_today(
	monkeypatch, config, post_response, final_status, expected
):
	responses = [httpx.Response(200, json=status()), post_response]
	if final_status:
		responses.append(httpx.Response(200, json=final_status))
	client, _, pending = mock_client(monkeypatch, responses)
	with client:
		assert execute_check_in(client, 'test', config.providers['anyrouter'], {}) is expected
	assert not pending


def test_refresh_then_authenticated_checkin_preserves_balance_reporting(monkeypatch, config, capsys):
	profile = {'success': True, 'data': {'quota': 1000000, 'used_quota': 500000}}
	client, requests, pending = mock_client(
		monkeypatch,
		[
			httpx.Response(200, json={'success': True, 'data': {'access_token': 'private-test-token'}}),
			httpx.Response(200, json=profile),
			httpx.Response(200, json=status()),
			httpx.Response(200, json={'success': True}),
			httpx.Response(200, json=profile),
		],
	)
	result, before, after = run_check_in_requests(
		{'new_api_refresh': 'test'}, AccountConfig(cookies={}, api_user='123'), 'test', config.providers['anyrouter']
	)
	assert result and before is not None and after is not None
	assert before['quota'] == after['quota'] == 2
	assert requests[0].url.path == '/api/user/auth/refresh'
	assert all(r.headers['Authorization'] == 'Bearer private-test-token' for r in requests[1:])
	assert all('new-api-user' not in r.headers for r in requests)
	assert 'private-test-token' not in capsys.readouterr().out
	assert not pending


@pytest.mark.parametrize('response', [httpx.Response(401), httpx.Response(200, json=[]), httpx.Response(200, json={})])
def test_invalid_session_stops_before_checkin(monkeypatch, config, response, capsys):
	_, requests, _ = mock_client(monkeypatch, [response])
	assert (
		run_check_in_requests({'session': 'old'}, AccountConfig(cookies={}), 'test', config.providers['anyrouter'])[0]
		is False
	)
	assert len(requests) == 1
	assert 'configure access_token or email + password' in capsys.readouterr().out


def test_browser_token_skips_refresh_and_failed_user_info_stops(monkeypatch, config):
	_, requests, _ = mock_client(monkeypatch, [httpx.Response(401)])
	assert not run_check_in_requests(
		{}, AccountConfig(cookies={}), 'test', config.providers['anyrouter'], access_token='browser-token'
	)[0]
	assert requests[0].url.path == '/api/user/self'
	assert requests[0].headers['Authorization'] == 'Bearer browser-token'
	assert len(requests) == 1


def test_agentrouter_keeps_cookie_auth_and_automatic_checkin(monkeypatch, config):
	profile = {'success': True, 'data': {'quota': 500000, 'used_quota': 0}}
	_, requests, _ = mock_client(monkeypatch, [httpx.Response(200, json=profile), httpx.Response(200, json=profile)])
	assert run_check_in_requests(
		{'session': 'test'}, AccountConfig(cookies={}, api_user='123'), 'test', config.providers['agentrouter']
	)[0]
	assert all(r.method == 'GET' and r.url.path == '/api/user/self' for r in requests)
	assert all(r.headers['new-api-user'] == '123' and 'Authorization' not in r.headers for r in requests)


async def test_password_login_passes_browser_access_token(monkeypatch, config):
	login = AsyncMock(return_value=BrowserLoginResult({'session': 'test'}, '123', 'browser-token'))
	monkeypatch.setattr('checkin.login_with_credentials', login)
	monkeypatch.setattr('checkin.run_check_in_requests', lambda *args, **kwargs: kwargs['access_token'])
	account = AccountConfig(cookies=None, email='test@example.com', password='test-password')
	assert await check_in_account(account, 0, config) == 'browser-token'


async def test_browser_verification_captures_token_only_from_verified_same_origin_profile():
	response = SimpleNamespace(
		url='https://anyrouter.top/api/user/self',
		status=200,
		json=AsyncMock(return_value={'success': True, 'data': {'id': 123}}),
		request=SimpleNamespace(headers={'authorization': 'Bearer browser-token'}),
	)
	listeners: dict[str, Any] = {}

	async def goto(*args, **kwargs):
		await listeners['response'](response)

	page = SimpleNamespace(
		on=lambda event, handler: listeners.update({event: handler}),
		remove_listener=lambda event, handler: listeners.pop(event),
		goto=goto,
		wait_for_load_state=AsyncMock(),
	)
	auth: dict[str, str] = {}
	assert await verify_browser_login(cast('Page', page), 'https://anyrouter.top/profile', 100, auth=auth) == {
		'id': 123
	}
	assert auth == {'access_token': 'browser-token'}
	assert not listeners


@pytest.mark.parametrize(
	'url,expected',
	[
		('https://anyrouter.top/dashboard/overview', True),
		('https://anyrouter.top/profile', True),
		('https://agentrouter.org/console', True),
		('https://anyrouter.top/sign-in?redirect=/dashboard/overview', False),
	],
)
async def test_logged_in_routes(url, expected):
	assert await is_logged_in(cast('Page', SimpleNamespace(url=url))) is expected


def test_anyrouter_cookie_accounts_can_omit_legacy_user_header(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', '[{"cookies":{"new_api_refresh":"test"}}]')
	accounts = load_accounts_config()
	assert accounts is not None and accounts[0].api_user is None


def test_personal_token_config_can_omit_other_credentials(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', '[{"access_token":" nap_test_only "}]')
	accounts = load_accounts_config()
	assert accounts is not None
	assert accounts[0].access_token == 'nap_test_only'
	assert accounts[0].cookies is None and accounts[0].api_user is None
	assert 'nap_test_only' not in repr(accounts[0])


@pytest.mark.parametrize('token', [None, '', '  ', 123, {}])
def test_invalid_personal_token_is_rejected(monkeypatch, token):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'access_token': token}]))
	assert load_accounts_config() is None


async def test_personal_token_takes_priority_and_signs_in(monkeypatch, config, capsys):
	config.providers['anyrouter'].bypass_method = None
	login = AsyncMock(side_effect=AssertionError('Token auth must not log in'))
	waf = AsyncMock(side_effect=AssertionError('No WAF needed'))
	monkeypatch.setattr('checkin.login_with_credentials', login)
	monkeypatch.setattr('checkin.prepare_cookies', waf)
	profile = {'success': True, 'data': {'quota': 500000, 'used_quota': 0}}
	_, requests, pending = mock_client(
		monkeypatch,
		[
			httpx.Response(200, json=profile),
			httpx.Response(200, json=status()),
			httpx.Response(200, json={'success': True}),
			httpx.Response(200, json=profile),
		],
	)
	account = AccountConfig(access_token='nap_test_only', email='test@example.com', password='unused')
	assert (await check_in_account(account, 0, config))[0]
	assert not pending
	assert [r.method for r in requests] == ['GET', 'GET', 'POST', 'GET']
	assert all(r.headers['Authorization'] == 'Bearer nap_test_only' for r in requests)
	assert all('new-api-user' not in r.headers for r in requests)
	assert 'nap_test_only' not in capsys.readouterr().out
	login.assert_not_called()
	waf.assert_not_called()


async def test_token_provider_without_waf_needs_no_cookies(monkeypatch, config):
	config.providers['anyrouter'].bypass_method = None
	monkeypatch.setattr('checkin.prepare_cookies', AsyncMock(side_effect=AssertionError('No WAF needed')))
	monkeypatch.setattr('checkin.run_check_in_requests', lambda *args, **kwargs: (True, None, None))
	assert (await check_in_account(AccountConfig(access_token='nap_test_only'), 0, config))[0]


async def test_personal_token_cannot_use_session_provider(config):
	assert not (await check_in_account(AccountConfig(provider='agentrouter', access_token='nap_test_only'), 0, config))[
		0
	]


async def test_token_waf_requests_stay_in_browser(config):
	import asyncio

	profile = {'success': True, 'data': {'quota': 500000, 'used_quota': 0}}
	payloads = deque([profile, status(), {'success': True}, profile])
	requests = []

	async def evaluate(script, request):
		requests.append(request)
		return {'status': 200, 'contentType': 'application/json', 'body': json.dumps(payloads.popleft())}

	transport = BrowserFetchTransport(SimpleNamespace(evaluate=evaluate), asyncio.get_running_loop())
	result = await asyncio.to_thread(
		run_check_in_requests,
		{},
		AccountConfig(),
		'test',
		config.providers['anyrouter'],
		access_token='nap_test_only',
		transport=transport,
	)
	assert result[0] and not payloads
	assert [r['method'] for r in requests] == ['GET', 'GET', 'POST', 'GET']
	assert all(r['headers']['authorization'] == 'Bearer nap_test_only' for r in requests)
	assert all(set(r['headers']) == {'accept', 'authorization'} for r in requests)


async def test_token_uses_browser_for_waf_and_closes_browser(monkeypatch, config):
	page = SimpleNamespace(goto=AsyncMock())
	browser = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
	monkeypatch.setattr('checkin.launch_async', AsyncMock(return_value=browser))
	monkeypatch.setattr('checkin.prepare_browser_page', AsyncMock())
	monkeypatch.setattr('checkin.wait_for_waf_ready', AsyncMock())
	monkeypatch.setattr('checkin.login_with_credentials', AsyncMock(side_effect=AssertionError('No login')))
	seen = []

	def run(*args, **kwargs):
		seen.append(kwargs)
		return True, None, None

	monkeypatch.setattr('checkin.run_check_in_requests', run)
	assert (await check_in_account(AccountConfig(access_token='nap_test_only'), 0, config))[0]
	assert isinstance(seen[0]['transport'], BrowserFetchTransport)
	assert seen[0]['access_token'] == 'nap_test_only'
	browser.close.assert_awaited_once()
