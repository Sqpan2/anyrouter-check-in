#!/usr/bin/env python3
"""PiLab（CCHP）钱包签到适配。"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

from utils.config import AccountConfig, ProviderConfig
from utils.proxy import get_proxy_server

UNITS_PER_DOLLAR = 10_000_000_000


class CchpError(ValueError):
	"""可安全记录的 CCHP 请求或校验错误。"""


class CchpAccessError(CchpError):
	"""权限不足或需要人工操作时立即停止，不重试签到。"""


def check_api_path(path: str) -> None:
	"""拒绝把带凭据的请求发送到绝对 URL。"""
	if not path.startswith('/api/') or '\\' in path:
		raise CchpError('CCHP requires a relative /api/ path')


class BrowserSession:
	"""在独立浏览器里保持同源 Cookie，写请求携带当前会话的 CSRF token。"""

	def __init__(self, page: Page, origin: str):
		"""关联当前页面和受信任的服务商源。"""
		self.page = page
		self.origin = origin
		self.csrf_token: str | None = None
		self.organization_id: str | None = None

	def request(
		self,
		method: str,
		path: str,
		*,
		body: dict[str, str] | None = None,
		idempotency_key: str | None = None,
		read_body: bool = True,
	) -> httpx.Response:
		"""由浏览器发送同源请求，不转发重定向或记录响应正文。"""
		check_api_path(path)
		headers = {'Accept': 'application/json'}
		if self.organization_id:
			headers['X-CCH-Organization'] = self.organization_id
		if method == 'POST' and self.csrf_token:
			headers['X-CSRF-Token'] = self.csrf_token
		if body is not None:
			headers['Content-Type'] = 'application/json'
		if idempotency_key:
			headers['Idempotency-Key'] = idempotency_key
		try:
			result = self.page.evaluate(
				"""async ({origin, path, method, headers, body, readBody}) => {
					const target = new URL(path, origin);
					if (location.origin !== origin || target.origin !== origin || !target.pathname.startsWith('/api/')) {
						throw new Error('Unexpected API origin or path');
					}
					const response = await fetch(target, {
						method, headers, body: body === null ? undefined : JSON.stringify(body),
						credentials: 'same-origin', mode: 'same-origin', redirect: 'error', cache: 'no-store',
						signal: AbortSignal.timeout(30000),
					});
					return [response.status, readBody && response.status === 200 ? await response.text() : ''];
				}""",
				{
					'origin': self.origin,
					'path': path,
					'method': method,
					'headers': headers,
					'body': body,
					'readBody': read_body,
				},
			)
		except PlaywrightError:
			raise CchpError('PiLab browser request failed or was redirected; check the site in a browser') from None
		return httpx.Response(result[0], text=result[1])


def check_response(status: int, action: str, *, using_token: bool = False) -> None:
	"""区分登录、权限、人机验证及限流错误，不展示服务商正文。"""
	prefix = f'CCHP {action} (HTTP {status})'
	if status == 202 and action == 'password login':
		raise CchpAccessError(f'{prefix}: multi-factor authentication is required; sign in on the website')
	if status == 428:
		raise CchpAccessError(f'{prefix}: human verification is required; use the website')
	if status == 429:
		raise CchpAccessError(f'{prefix}: rate limited by the site')
	if status == 401:
		if using_token:
			raise CchpAccessError(f'{prefix}: check that the management token is valid for this site')
		if action == 'password login':
			raise CchpAccessError(f'{prefix}: check the PiLab email and password')
		raise CchpAccessError(f'{prefix}: the browser session was not accepted; sign in on the website')
	if status == 403:
		if using_token:
			raise CchpAccessError(f'{prefix}: check wallet:read / wallet:use permissions and site requirements')
		raise CchpAccessError(f'{prefix}: access denied by the site; check the account on the website')
	if status != 200:
		raise CchpError(f'{prefix}: unexpected response')


def request_data(client: httpx.Client | BrowserSession, method: str, path: str, *, action: str = 'wallet API') -> dict:
	"""读取服务商接口的 JSON 对象，不记录响应正文。"""
	check_api_path(path)
	response = client.request(method, path)
	check_response(response.status_code, action, using_token=not isinstance(client, BrowserSession))
	try:
		data = response.json()
	except ValueError:
		raise CchpError(f'CCHP {action} response is not JSON') from None
	if not isinstance(data, dict):
		raise CchpError(f'CCHP {action} returned invalid data')
	return data


def get_csrf_token(data: dict) -> str:
	"""从匿名或已登录会话读取站点发放的 CSRF token。"""
	token = data.get('csrf_token')
	if not isinstance(token, str) or not token:
		raise CchpError('Missing PiLab session CSRF token; check the account on the website')
	return token


def select_organization(client: BrowserSession, me: dict) -> dict:
	"""沿用网站当前组织；否则使用有效默认组织或唯一成员组织。"""
	active_id = me.get('activeOrganizationId')
	if isinstance(active_id, str) and active_id:
		client.organization_id = active_id
		return me
	organizations = me.get('organizations')
	if not isinstance(organizations, list):
		raise CchpError('PiLab did not return the organizations for this account')
	organization_ids = {
		entry['id']
		for entry in organizations
		if isinstance(entry, dict) and isinstance(entry.get('id'), str) and entry['id']
	}
	default_id = me.get('defaultOrganizationId')
	if isinstance(default_id, str) and default_id in organization_ids:
		client.organization_id = default_id
	elif len(organization_ids) == 1:
		client.organization_id = next(iter(organization_ids))
	else:
		raise CchpError('PiLab has no unambiguous wallet; open the website and set a default organization')
	selected = request_data(client, 'GET', '/api/account/me', action='organization selection')
	if selected.get('activeOrganizationId') != client.organization_id:
		raise CchpError('PiLab did not confirm the selected organization; check it on the website')
	return selected


def login_with_password(client: BrowserSession, provider: ProviderConfig, email: str, password: str) -> None:
	"""只尝试一次密码登录，再确认站点建立了浏览器会话。"""
	client.csrf_token = get_csrf_token(request_data(client, 'GET', '/api/auth/csrf', action='login CSRF'))
	response = client.request(
		'POST',
		provider.login_api_path,
		body={'email': email, 'password': password},
		idempotency_key=uuid4().hex,
		read_body=False,
	)
	check_response(response.status_code, 'password login')
	me = request_data(client, 'GET', '/api/account/me', action='account session')
	user = me.get('user')
	if isinstance(user, dict) and user.get('passwordChangeRequired') is True:
		raise CchpAccessError('PiLab requires a password change; sign in on the website')
	client.csrf_token = get_csrf_token(select_organization(client, me))


@contextmanager
def open_client(
	account: AccountConfig, provider: ProviderConfig, account_name: str
) -> Iterator[httpx.Client | BrowserSession]:
	"""选择显式管理 Token 或临时浏览器会话，退出时关闭连接。"""
	domain = httpx.URL(provider.domain)
	if domain.scheme != 'https' or not domain.host or domain.userinfo or domain.raw_path != b'/' or domain.fragment:
		raise CchpError('CCHP requires an HTTPS provider origin')
	proxy = get_proxy_server(use_proxy=provider.use_proxy)
	if provider.use_proxy and not proxy:
		print(f'⚠️ {account_name}: Provider requires proxy but CHECKIN_PROXY_URL is not set')
	if account.access_token:
		if not account.access_token.startswith('cch_auth_live_'):
			raise CchpError('PiLab access_token must be a cch_auth_live_ management token')
		with httpx.Client(
			base_url=domain,
			timeout=30.0,
			proxy=proxy,
			follow_redirects=False,
			headers={'Accept': 'application/json', 'Authorization': f'Bearer {account.access_token}'},
		) as client:
			yield client
		return
	if (
		not isinstance(account.email, str)
		or not account.email.strip()
		or not isinstance(account.password, str)
		or not account.password
	):
		raise CchpError('PiLab requires email and password, or a management access_token')
	if not provider.login_path.startswith('/') or provider.login_path.startswith('//') or '\\' in provider.login_path:
		raise CchpError('CCHP requires a relative login_path')
	origin = str(domain.copy_with(path='', fragment=None))
	with sync_playwright() as playwright:
		if not Path(playwright.chromium.executable_path).is_file():
			raise CchpError('Install PiLab Chromium with: uv run python -m playwright install --no-shell chromium')
		with playwright.chromium.launch(
			channel='chromium', headless=True, proxy={'server': proxy} if proxy else None
		) as browser:
			page = browser.new_page()
			response = page.goto(f'{origin}{provider.login_path}', wait_until='domcontentloaded', timeout=30000)
			if response is None:
				raise CchpError('PiLab login page did not respond')
			check_response(response.status, 'login page')
			session = BrowserSession(page, origin)
			login_with_password(session, provider, account.email.strip(), account.password)
			yield session


def get_user_info(client: httpx.Client | BrowserSession, provider: ProviderConfig) -> dict:
	"""读取钱包可用余额；CCHP 计费单位除以 10¹⁰ 后是美元。"""
	units = request_data(client, 'GET', provider.user_info_path).get('balanceUnits')
	if type(units) is not int:
		raise CchpError('Invalid CCHP wallet balance')
	balance = units / UNITS_PER_DOLLAR
	return {
		'success': True,
		'type': 'cchp',
		'quota': balance,
		'used_quota': None,
		'display': f'💰 钱包余额: ${balance:.3f}',
	}


def get_check_in_status(client: httpx.Client | BrowserSession, provider: ProviderConfig) -> dict:
	"""使用站点返回的活动日和签到状态，不按本地日期判断。"""
	status = request_data(client, 'GET', provider.sign_in_status_path)
	if (
		not isinstance(status.get('enabled'), bool)
		or not isinstance(status.get('checkedInToday'), bool)
		or not isinstance(status.get('day'), str)
		or not status['day']
	):
		raise CchpError('Invalid CCHP check-in status')
	return status


def submit_check_in(client: httpx.Client | BrowserSession, provider: ProviderConfig, day: str) -> float | None:
	"""只提交一次签到，即使结果不明确也只读回同一活动日的状态。"""
	if not provider.sign_in_path:
		raise CchpError('CCHP requires sign_in_path')
	result = {}
	submit_error = None
	try:
		result = request_data(client, 'POST', provider.sign_in_path)
	except CchpAccessError:
		raise
	except (httpx.HTTPError, CchpError) as error:
		submit_error = error
	status = get_check_in_status(client, provider)
	if status['day'] != day or not status['checkedInToday']:
		if submit_error:
			raise submit_error
		raise CchpError('Check-in was not confirmed for the same activity day')
	units = result.get('rewardUnits')
	return units / UNITS_PER_DOLLAR if type(units) is int and units >= 0 else None


def run_check_in(
	account: AccountConfig, account_name: str, provider: ProviderConfig
) -> tuple[bool, dict | None, dict | None]:
	"""登录后查询钱包，并在尚未签到时执行签到。"""
	before = None
	try:
		with open_client(account, provider, account_name) as client:
			before = get_user_info(client, provider)
			print(f'ℹ️ {account_name}: {before["display"]}')
			status = get_check_in_status(client, provider)
			already_checked = status['checkedInToday']
			if already_checked:
				after, reward = before.copy(), None
			else:
				if not status['enabled']:
					raise CchpError('Check-in feature is disabled')
				reward = submit_check_in(client, provider, status['day'])
				after = get_user_info(client, provider)
			after.update(check_in_reward=reward, already_checked_in=already_checked)
			message = 'Already checked in today' if already_checked else 'Check-in confirmed'
			print(f'✅ {account_name}: {message}')
			return True, before, after
	except (httpx.HTTPError, httpx.InvalidURL, PlaywrightError, ValueError) as error:
		# HTTP/配置异常可能包含请求地址或凭据，仅输出自定义错误信息。
		message = str(error) if isinstance(error, CchpError) else type(error).__name__
		print(f'❌ {account_name}: CCHP check-in failed - {message}')
		return False, before, {'success': False, 'error': message}


def format_check_in_notification(name: str, before: dict, after: dict) -> str:
	"""展示钱包余额与实际签到奖励，不用余额差推算奖励。"""
	lines = [
		f'📝 {name}',
		f'  签到前: 钱包余额 ${before["quota"]:.3f}',
		f'  签到后: 钱包余额 ${after["quota"]:.3f}',
	]
	if after['already_checked_in']:
		lines.append('  今日已签到')
	elif after['check_in_reward'] is not None:
		lines.append(f'  签到获得: +${after["check_in_reward"]:.3f}')
	else:
		lines.append('  签到状态已确认，奖励金额未返回')
	return '\n'.join(lines)
