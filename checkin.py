#!/usr/bin/env python3
"""
AnyRouter.top 自动签到脚本
"""

import asyncio
import concurrent.futures
import hashlib
import json
import os
import sys
from datetime import datetime

if hasattr(sys.stdout, 'reconfigure'):
	sys.stdout.reconfigure(line_buffering=True)
if hasattr(sys.stderr, 'reconfigure'):
	sys.stderr.reconfigure(line_buffering=True)

import httpx
from cloakbrowser import launch_async
from dotenv import load_dotenv

from utils.browser import (
	BrowserLoginResult,
	has_session_cookie,
	is_logged_in,
	launch_login_context,
	load_browser_login_settings,
	login_with_email_form,
	navigate_login_page,
	prepare_browser_page,
	save_login_screenshot,
	take_pending_screenshots,
	verify_browser_login,
	wait_for_waf_ready,
)
from utils.cchp import format_check_in_notification as format_cchp_notification
from utils.cchp import run_check_in as run_cchp_check_in
from utils.config import AccountConfig, AppConfig, load_accounts_config
from utils.debug import debug_print, is_debug_enabled
from utils.notify import notify
from utils.proxy import get_playwright_proxy, get_proxy_server
from utils.sub2api import format_check_in_notification as format_sub2api_notification
from utils.sub2api import run_check_in as run_sub2api_check_in

load_dotenv()

BALANCE_HASH_FILE = 'balance_hash.txt'
# agentrouter 的 WAF 会对同一出口 IP 的连续请求触发 JS 挑战，账号之间需要间隔
AGENTROUTER_INTERVAL_SECONDS = 60


def load_balance_hash():
	"""加载余额hash"""
	try:
		if os.path.exists(BALANCE_HASH_FILE):
			with open(BALANCE_HASH_FILE, 'r', encoding='utf-8') as f:
				return f.read().strip()
	except Exception:  # nosec B110
		pass
	return None


def save_balance_hash(balance_hash):
	"""保存余额hash"""
	try:
		with open(BALANCE_HASH_FILE, 'w', encoding='utf-8') as f:
			f.write(balance_hash)
	except Exception as e:
		print(f'Warning: Failed to save balance hash: {e}')


def generate_balance_hash(balances):
	"""生成余额数据的hash"""
	simple_balances = (
		{
			k: {
				'quota': v.get('quota'),
				'used': v.get('used'),
				**({'free_balance': v['free_balance']} if 'free_balance' in v else {}),
			}
			for k, v in balances.items()
		}
		if balances
		else {}
	)
	balance_json = json.dumps(simple_balances, sort_keys=True, separators=(',', ':'))
	return hashlib.sha256(balance_json.encode('utf-8')).hexdigest()[:16]


def parse_cookies(cookies_data):
	"""解析 cookies 数据"""
	if isinstance(cookies_data, dict):
		return cookies_data

	if isinstance(cookies_data, str):
		cookies_dict = {}
		for cookie in cookies_data.split(';'):
			if '=' in cookie:
				key, value = cookie.strip().split('=', 1)
				cookies_dict[key] = value
		return cookies_dict
	return {}


async def get_waf_cookies_with_browser(
	account_name: str,
	login_url: str,
	required_cookies: list[str],
	*,
	use_proxy: bool = False,
):
	"""使用浏览器获取 WAF cookies"""
	print(f'🔄 {account_name}: Starting browser to get WAF cookies...')

	launch_kwargs: dict = {'headless': True}
	proxy = get_playwright_proxy(use_proxy=use_proxy)
	if proxy:
		launch_kwargs['proxy'] = proxy
	browser = await launch_async(**launch_kwargs)

	try:
		page = await browser.new_page()
		await prepare_browser_page(page)
		print(f'🔄 {account_name}: Access login page to get initial cookies...')

		await page.goto(login_url, wait_until='domcontentloaded')
		await wait_for_waf_ready(page)

		cookies = await page.context.cookies()

		waf_cookies = {}
		for cookie in cookies:
			cookie_name = cookie.get('name')
			cookie_value = cookie.get('value')
			if cookie_name in required_cookies and cookie_value is not None:
				waf_cookies[cookie_name] = cookie_value

		print(f'ℹ️ {account_name}: Got {len(waf_cookies)} WAF cookies')

		missing_cookies = [c for c in required_cookies if c not in waf_cookies]

		if missing_cookies:
			print(f'❌ {account_name}: Missing WAF cookies: {missing_cookies}')
			await browser.close()
			return None

		print(f'✅ {account_name}: Successfully got all WAF cookies')
		await browser.close()
		return waf_cookies

	except Exception as e:
		print(f'❌ {account_name}: Error occurred while getting WAF cookies: {e}')
		await browser.close()
		return None


async def login_with_credentials(
	account_name: str,
	provider_config,
	provider_name: str,
	email: str,
	password: str,
) -> BrowserLoginResult | None:
	"""使用邮箱密码通过浏览器登录，返回 cookies 与拦截到的 api user id。"""
	print(f'🔄 {account_name}: Logging in with email/password...')

	login_url = f'{provider_config.domain}{provider_config.login_path}'
	settings = load_browser_login_settings(
		account_name,
		provider_name,
		persist_profile=provider_config.persist_profile,
	)
	timeout_ms = settings.wait_timeout_ms

	debug_print(
		f'ℹ️ {account_name}: Browser profile={settings.profile_dir}, '
		f'persist={settings.persist_profile}, headless={settings.headless}, '
		f'humanize={settings.humanize}, timeout={timeout_ms}ms'
	)

	print(
		f'ℹ️ {account_name}: Provider proxy={"enabled" if provider_config.use_proxy else "disabled"} ({provider_name})'
	)

	try:
		context = await launch_login_context(settings, use_proxy=provider_config.use_proxy)
	except Exception as e:
		print(f'❌ {account_name}: Browser launch failed: {e}')
		return None

	page = None
	try:
		page = await context.new_page()
		await prepare_browser_page(page)
		await navigate_login_page(
			page,
			login_url,
			timeout_ms,
			provider=provider_name,
			account_name=account_name,
		)

		if not await is_logged_in(page):
			if await has_session_cookie(page):
				print(f'⚠️ {account_name}: Stale session cookie on login page, forcing email login')
			await save_login_screenshot(page, provider_name, account_name, 'before-email-login')
			await login_with_email_form(
				page,
				email,
				password,
				timeout_ms,
				provider=provider_name,
				account_name=account_name,
			)
		else:
			print(f'ℹ️ {account_name}: Browser profile already logged in')

		console_url = f'{provider_config.domain}{provider_config.console_path}'
		auth: dict[str, str] = {}
		user_profile = await verify_browser_login(page, console_url, timeout_ms, auth=auth)
		if not user_profile:
			cookies = await context.cookies()
			cookie_names = [c.get('name') for c in cookies if c.get('name')]
			print(f'❌ {account_name}: Login failed - /api/user/self not verified')
			debug_print(f'ℹ️ {account_name}: Current URL: {page.url}')
			debug_print(f'ℹ️ {account_name}: Got cookies: {cookie_names}')
			await save_login_screenshot(page, provider_name, account_name, 'not-authenticated')
			await context.close()
			return None

		cookies = await context.cookies()
		all_cookies = {
			cookie['name']: cookie['value'] for cookie in cookies if cookie.get('name') and cookie.get('value')
		}
		api_user = str(user_profile['id']) if user_profile.get('id') is not None else None
		access_token = auth.get('access_token')
		if provider_config.auth_mode == 'bearer' and not access_token:
			print(f'❌ {account_name}: Login verification did not provide a Bearer access token')
			await context.close()
			return None

		success_msg = f'✅ {account_name}: Login successful, got {len(all_cookies)} cookies'
		if is_debug_enabled() and api_user:
			success_msg += f', api_user={api_user}'
		print(success_msg)
		await context.close()
		return BrowserLoginResult(cookies=all_cookies, api_user=api_user, access_token=access_token)

	except Exception as e:
		print(f'❌ {account_name}: Error during login: {e}')
		if page is not None:
			await save_login_screenshot(page, provider_name, account_name, 'login-error')
		await context.close()
		return None


def get_user_info(client, headers, user_info_url: str):
	"""获取用户信息"""
	try:
		response = client.get(user_info_url, headers=headers, timeout=30)

		if response.status_code == 200:
			try:
				data = response.json()
			except ValueError:
				content_type = response.headers.get('content-type', 'unknown')
				snippet = ' '.join(response.text[:120].split())
				return {
					'success': False,
					'error': f'Failed to get user info: non-JSON response ({content_type}): {snippet}',
				}
			if not data.get('success'):
				return {'success': False, 'error': f'Failed to get user info: {data.get("message", "unknown reason")}'}
			user_data = data.get('data', {})
			quota = round(user_data.get('quota', 0) / 500000, 2)
			used_quota = round(user_data.get('used_quota', 0) / 500000, 2)
			return {
				'success': True,
				'quota': quota,
				'used_quota': used_quota,
				'display': f'💰 Current balance: ${quota}, Used: ${used_quota}',
			}
		return {'success': False, 'error': f'Failed to get user info: HTTP {response.status_code}'}
	except Exception as e:
		return {'success': False, 'error': f'Failed to get user info: {str(e)[:50]}...'}


async def prepare_cookies(account_name: str, provider_config, user_cookies: dict) -> dict | None:
	"""准备请求所需的 cookies（可能包含 WAF cookies）"""
	waf_cookies = {}

	if provider_config.needs_waf_cookies():
		login_url = f'{provider_config.domain}{provider_config.login_path}'
		waf_cookies = await get_waf_cookies_with_browser(
			account_name,
			login_url,
			provider_config.waf_cookie_names,
			use_proxy=provider_config.use_proxy,
		)
		if not waf_cookies:
			print(f'❌ {account_name}: Unable to get WAF cookies')
			return None
	else:
		print(f'ℹ️ {account_name}: Bypass WAF not required, using user cookies directly')

	return {**waf_cookies, **user_cookies}


def execute_check_in(client, account_name: str, provider_config, headers: dict):
	"""执行签到请求"""
	if provider_config.auth_mode == 'bearer':
		return execute_bearer_check_in(client, account_name, provider_config, headers)
	print(f'🔗 {account_name}: Executing check-in')

	checkin_headers = headers.copy()
	checkin_headers.update({'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'})

	sign_in_url = f'{provider_config.domain}{provider_config.sign_in_path}'
	response = client.post(sign_in_url, headers=checkin_headers, timeout=30)

	print(f'📡 {account_name}: Response status code {response.status_code}')

	if response.status_code == 200:
		try:
			result = response.json()
			if result.get('ret') == 1 or result.get('code') == 0 or result.get('success'):
				print(f'✅ {account_name}: Check-in successful!')
				return True
			else:
				error_msg = result.get('msg', result.get('message', 'Unknown error'))
				already_checked_keywords = ['已经签到', '已签到', '重复签到', 'already checked', 'already signed']
				if any(keyword in error_msg.lower() for keyword in already_checked_keywords):
					print(f'✅ {account_name}: Already checked in today')
					return True
				print(f'❌ {account_name}: Check-in failed - {error_msg}')
				return False
		except json.JSONDecodeError:
			if 'success' in response.text.lower():
				print(f'✅ {account_name}: Check-in successful!')
				return True
			else:
				print(f'❌ {account_name}: Check-in failed - Invalid response format')
				return False
	else:
		print(f'❌ {account_name}: Check-in failed - HTTP {response.status_code}')
		return False


def execute_bearer_check_in(client, account_name: str, provider_config, headers: dict) -> bool:
	"""新版签到：先查询当日状态，再提交；只接受明确的服务端成功状态。"""
	url = f'{provider_config.domain}{provider_config.sign_in_path}'
	params = {'month': datetime.now().strftime('%Y-%m')}
	response = client.get(url, params=params, headers=headers, timeout=30)
	try:
		status = response.json()
		data = status.get('data') if isinstance(status, dict) else None
		stats = data.get('stats') if isinstance(data, dict) else None
		if (
			response.status_code != 200
			or not isinstance(status, dict)
			or status.get('success') is not True
			or not isinstance(data, dict)
			or not isinstance(stats, dict)
		):
			print(f'❌ {account_name}: Failed to query check-in status (HTTP {response.status_code})')
			return False
		if data.get('enabled') is False:
			print(f'❌ {account_name}: Check-in feature is disabled')
			return False
		if stats.get('checked_in_today') is True:
			print(f'✅ {account_name}: Already checked in today')
			return True
		if stats.get('checked_in_today') is not False:
			print(f'❌ {account_name}: Invalid check-in status')
			return False
	except ValueError:
		print(f'❌ {account_name}: Check-in status is not JSON')
		return False

	response = client.post(url, headers=headers, timeout=30)
	try:
		result = response.json()
	except ValueError:
		print(f'❌ {account_name}: Check-in returned non-JSON response (HTTP {response.status_code})')
		return False
	if response.status_code == 200 and isinstance(result, dict) and result.get('success') is True:
		print(f'✅ {account_name}: Check-in successful!')
		return True
	# 并发签到可能在查询后完成，重新读取权威状态，而不是依赖错误文案判成功。
	if response.status_code in (200, 400, 409):
		verification = client.get(url, params=params, headers=headers, timeout=30)
		try:
			payload = verification.json()
			if (
				verification.status_code == 200
				and isinstance(payload, dict)
				and payload.get('success') is True
				and payload.get('data', {}).get('stats', {}).get('checked_in_today') is True
			):
				print(f'✅ {account_name}: Already checked in today')
				return True
		except (ValueError, AttributeError):
			pass
	print(
		f'❌ {account_name}: Check-in failed (HTTP {response.status_code}); check /profile for verification requirements'
	)
	return False


def refresh_access_token(client, account_name: str, provider_config, headers: dict) -> str | None:
	"""使用新版会话 cookie 换取短期访问令牌，不输出认证响应。"""
	response = client.post(f'{provider_config.domain}/api/user/auth/refresh', headers=headers, timeout=30)
	try:
		payload = response.json()
		data = payload.get('data') if isinstance(payload, dict) else None
		if (
			response.status_code == 200
			and isinstance(payload, dict)
			and payload.get('success') is True
			and isinstance(data, dict)
		):
			token = data.get('access_token')
			if isinstance(token, str) and token:
				return token
	except ValueError:
		pass
	print(
		f'❌ {account_name}: Session refresh failed (HTTP {response.status_code}). '
		'AnyRouter legacy session cookies are no longer supported; configure access_token or email + password.'
	)
	return None


def format_check_in_notification(detail: dict) -> str:
	"""格式化账号完整内容，外层统一添加账号之间的分隔线。"""
	if detail.get('type') == 'sub2api':
		return format_sub2api_notification(detail['name'], detail['before'], detail['after'])
	if detail.get('type') == 'cchp':
		return format_cchp_notification(detail['name'], detail['before'], detail['after'])
	lines = [
		f'📝 {detail["name"]}',
		f'  签到前: 余额 ${detail["before_quota"]:.2f}',
		f'  签到后: 余额 ${detail["after_quota"]:.2f}',
	]

	has_reward = detail['check_in_reward'] != 0
	has_usage = detail['usage_increase'] != 0

	if has_reward or has_usage:
		if not has_reward and has_usage:
			lines.append('  今日已签到（期间有使用）')

		if has_usage:
			lines.append(f'  期间消耗: ${detail["usage_increase"]:.2f}')

		if detail['balance_change'] != 0:
			change_symbol = '+' if detail['balance_change'] > 0 else ''
			lines.append(f'  余额变化: {change_symbol}${detail["balance_change"]:.2f}')
	else:
		lines.append('  今日已签到，无变化')

	return '\n'.join(lines)


async def check_in_account(account: AccountConfig, account_index: int, app_config: AppConfig):
	"""为单个账号执行签到操作"""
	account_name = account.get_display_name(account_index)
	print(f'🔄 Starting to process {account_name}')

	provider_config = app_config.get_provider(account.provider)
	if not provider_config:
		print(f'❌ {account_name}: Provider "{account.provider}" not found in configuration')
		return False, None, None

	print(f'ℹ️ {account_name}: Using provider "{account.provider}" ({provider_config.domain})')
	if provider_config.type == 'sub2api':
		return await asyncio.to_thread(run_sub2api_check_in, account, account_name, provider_config)
	if provider_config.type == 'cchp':
		return await asyncio.to_thread(run_cchp_check_in, account, account_name, provider_config)

	# 显式访问令牌优先，其次邮箱密码，最后会话 cookies。
	all_cookies: dict | None = None
	resolved_api_user: str | None = None
	access_token: str | None = None
	auth_method = None
	if account.access_token:
		if provider_config.auth_mode != 'bearer':
			print(f'❌ {account_name}: access_token requires a provider with auth_mode=bearer')
			return False, None, None
		access_token = account.access_token.strip()
		all_cookies = {}
		if provider_config.needs_waf_cookies():
			return await run_browser_token_check_in(account, account_name, provider_config)
		auth_method = 'access token'
	elif account.has_login_credentials():
		print(f'ℹ️ {account_name}: Attempting email/password login (priority)...')
		assert account.email is not None and account.password is not None
		login_result = await login_with_credentials(
			account_name,
			provider_config,
			account.provider,
			account.email,
			account.password,
		)
		if login_result:
			all_cookies = login_result.cookies
			resolved_api_user = login_result.api_user
			access_token = login_result.access_token
			auth_method = 'email/password'
		else:
			print(f'❌ {account_name}: Email/password login failed, will not use stale session cookies')
			return False, None, None
	else:
		user_cookies = parse_cookies(account.cookies)
		if not user_cookies:
			print(f'❌ {account_name}: Invalid configuration format')
			return False, None, None
		all_cookies = await prepare_cookies(account_name, provider_config, user_cookies)
		auth_method = 'session cookies'

	if not all_cookies and not access_token:
		return False, None, None

	print(f'🔑 {account_name}: Using auth method -> {auth_method}')

	return run_check_in_requests(
		all_cookies or {},
		account,
		account_name,
		provider_config,
		api_user_override=resolved_api_user,
		access_token=access_token,
		use_proxy=provider_config.use_proxy,
	)


class BrowserFetchTransport(httpx.BaseTransport):
	"""在同一浏览器会话中发送 API 请求，保留 WAF 所需的连接环境。"""

	def __init__(self, page, loop):
		self.page = page
		self.loop = loop

	def handle_request(self, request: httpx.Request) -> httpx.Response:
		async def fetch():
			return await self.page.evaluate(
				"""async ({url, method, headers}) => {
					const response = await fetch(url, {
						method, headers, credentials: 'include', redirect: 'error',
						signal: AbortSignal.timeout(30000)
					});
					return {status: response.status, body: await response.text(),
						contentType: response.headers.get('content-type') || ''};
				}""",
				{
					'url': str(request.url),
					'method': request.method,
					'headers': {k: v for k, v in request.headers.items() if k.lower() in ('authorization', 'accept')},
				},
			)

		future = asyncio.run_coroutine_threadsafe(fetch(), self.loop)
		try:
			result = future.result(timeout=35)
		except concurrent.futures.TimeoutError:
			future.cancel()
			raise httpx.ReadTimeout('Browser API request timed out', request=request) from None
		return httpx.Response(result['status'], text=result['body'], headers={'content-type': result['contentType']})


async def run_browser_token_check_in(account: AccountConfig, account_name: str, provider_config):
	"""访问令牌无需账号登录，在通过 WAF 的浏览器内完成签到。"""
	browser = None
	try:
		print(f'🔑 {account_name}: Using access token in browser session')
		browser = await launch_async(headless=True, proxy=get_playwright_proxy(use_proxy=provider_config.use_proxy))
		page = await browser.new_page()
		await prepare_browser_page(page)
		await page.goto(f'{provider_config.domain}{provider_config.login_path}', wait_until='domcontentloaded')
		await wait_for_waf_ready(page)
		transport = BrowserFetchTransport(page, asyncio.get_running_loop())
		return await asyncio.to_thread(
			run_check_in_requests,
			{},
			account,
			account_name,
			provider_config,
			access_token=account.access_token,
			transport=transport,
		)
	except Exception:
		print(f'❌ {account_name}: Browser token check-in failed; check network and WAF requirements')
		return False, None, None
	finally:
		if browser is not None:
			await browser.close()


def run_check_in_requests(
	all_cookies: dict,
	account: AccountConfig,
	account_name: str,
	provider_config,
	*,
	api_user_override: str | None = None,
	access_token: str | None = None,
	use_proxy: bool = False,
	transport: httpx.BaseTransport | None = None,
) -> tuple[bool, dict | None, dict | None]:
	"""执行 HTTP 签到请求（同步，避免在 async 上下文中使用阻塞 httpx）。"""
	try:
		client_kwargs: dict = {'http2': True, 'timeout': 30.0}
		if transport is not None:
			client_kwargs['transport'] = transport
			client_kwargs['trust_env'] = False
		proxy_url = get_proxy_server(use_proxy=use_proxy)
		if proxy_url:
			client_kwargs['proxy'] = proxy_url
			if is_debug_enabled():
				print(f'ℹ️ {account_name}: HTTP client proxy enabled: {proxy_url}')
			else:
				print(f'ℹ️ {account_name}: HTTP client proxy enabled')
		elif use_proxy:
			print(f'⚠️ {account_name}: Provider requires proxy but CHECKIN_PROXY_URL is not set')

		with httpx.Client(**client_kwargs) as client:
			client.cookies.update(all_cookies)

			headers = {
				'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36',
				'Accept': 'application/json, text/plain, */*',
				'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
				'Accept-Encoding': 'gzip, deflate, br, zstd',
				'Referer': provider_config.domain,
				'Origin': provider_config.domain,
				'Connection': 'keep-alive',
				'Sec-Fetch-Dest': 'empty',
				'Sec-Fetch-Mode': 'cors',
				'Sec-Fetch-Site': 'same-origin',
			}

			api_user = api_user_override or account.api_user
			if provider_config.auth_mode == 'bearer':
				access_token = access_token or refresh_access_token(client, account_name, provider_config, headers)
				if not access_token:
					return False, None, None
				headers['Authorization'] = f'Bearer {access_token}'
			elif api_user:
				headers[provider_config.api_user_key] = api_user

			user_info_url = f'{provider_config.domain}{provider_config.user_info_path}'
			user_info_before = get_user_info(client, headers, user_info_url)
			if user_info_before and user_info_before.get('success'):
				print(user_info_before['display'])
			elif user_info_before:
				print(user_info_before.get('error', 'Unknown error'))
			if provider_config.auth_mode == 'bearer' and not user_info_before.get('success'):
				return False, user_info_before, None

			if provider_config.needs_manual_check_in():
				success = execute_check_in(client, account_name, provider_config, headers)
				user_info_after = get_user_info(client, headers, user_info_url)
				return success, user_info_before, user_info_after

			user_info_after = get_user_info(client, headers, user_info_url)
			if user_info_after and user_info_after.get('success'):
				print(f'ℹ️ {account_name}: Check-in completed automatically (triggered by user info request)')
				return True, user_info_before, user_info_after
			error = user_info_after.get('error', 'Unknown error') if user_info_after else 'Unknown error'
			print(f'❌ {account_name}: Auto check-in failed - {error}')
			return False, user_info_before, user_info_after

	except Exception as e:
		print(f'❌ {account_name}: Error occurred during check-in process - {str(e)[:50]}...')
		return False, None, None


async def main():
	"""主函数"""
	if is_debug_enabled():
		print('ℹ️ DEBUG_MODE enabled')
		proxy_server = os.getenv('CHECKIN_PROXY_URL', '').strip()
		if proxy_server:
			print(f'ℹ️ Proxy endpoint available: {proxy_server} (enabled per provider use_proxy)')
		else:
			print('ℹ️ CHECKIN_PROXY_URL not set; providers with use_proxy=true will run without proxy')
	else:
		print('ℹ️ Debug mode disabled (set DEBUG_MODE=true to enable screenshots and verbose logs)')

	print('🤖 AnyRouter.top multi-account auto check-in script started')
	print(f'📅 Execution time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')

	app_config = AppConfig.load_from_env()
	print(f'ℹ️ Loaded {len(app_config.providers)} provider configuration(s)')
	if is_debug_enabled():
		for provider_name, provider in sorted(app_config.providers.items()):
			print(f'ℹ️ Provider "{provider_name}": use_proxy={provider.use_proxy}')

	accounts = load_accounts_config()
	if not accounts:
		error_msg = '❌ Unable to load account configuration, program exits'
		print(error_msg)
		notify.push_message('AnyRouter Check-in Alert', error_msg, msg_type='text')
		sys.exit(1)

	print(f'ℹ️ Found {len(accounts)} account configurations')

	last_balance_hash = load_balance_hash()

	success_count = 0
	total_count = len(accounts)
	notification_content = []
	current_balances = {}
	account_check_in_details = {}
	need_notify = False
	balance_changed = False
	agentrouter_processed = False

	for i, account in enumerate(accounts):
		account_key = f'account_{i + 1}'
		if account.provider == 'agentrouter':
			if agentrouter_processed:
				print(f'⏳ Waiting {AGENTROUTER_INTERVAL_SECONDS}s before next agentrouter account')
				await asyncio.sleep(AGENTROUTER_INTERVAL_SECONDS)
			agentrouter_processed = True
		try:
			success, user_info_before, user_info_after = await check_in_account(account, i, app_config)
			if success:
				success_count += 1

			should_notify_this_account = False

			if not success:
				should_notify_this_account = True
				need_notify = True
				account_name = account.get_display_name(i)
				print(f'🔔 {account_name} failed, will send notification')

			if user_info_after and user_info_after.get('success'):
				current_quota = user_info_after['quota']
				current_used = user_info_after['used_quota']
				current_balances[account_key] = {'quota': current_quota, 'used': current_used}
				if 'free_balance' in user_info_after:
					current_balances[account_key]['free_balance'] = user_info_after['free_balance']

				if (
					user_info_before
					and user_info_before.get('success')
					and user_info_after.get('type') in ('sub2api', 'cchp')
				):
					account_check_in_details[account_key] = {
						'name': account.get_display_name(i),
						'type': user_info_after['type'],
						'before': user_info_before,
						'after': user_info_after,
					}
				elif user_info_before and user_info_before.get('success'):
					before_quota = user_info_before['quota']
					before_used = user_info_before['used_quota']
					after_quota = user_info_after['quota']
					after_used = user_info_after['used_quota']

					total_before = before_quota + before_used
					total_after = after_quota + after_used

					check_in_reward = total_after - total_before
					usage_increase = after_used - before_used
					balance_change = after_quota - before_quota

					account_check_in_details[account_key] = {
						'name': account.get_display_name(i),
						'before_quota': before_quota,
						'before_used': before_used,
						'after_quota': after_quota,
						'after_used': after_used,
						'check_in_reward': check_in_reward,
						'usage_increase': usage_increase,
						'balance_change': balance_change,
						'success': success,
					}

			if should_notify_this_account:
				account_name = account.get_display_name(i)
				status = '✅' if success else '❌'
				account_result = f'{status} {account_name}'
				if user_info_after and user_info_after.get('success'):
					account_result += f'\n{user_info_after["display"]}'
				elif user_info_after:
					account_result += f'\n{user_info_after.get("error", "Unknown error")}'
				notification_content.append(account_result)

		except Exception as e:
			account_name = account.get_display_name(i)
			print(f'❌ {account_name} processing exception: {e}')
			need_notify = True
			notification_content.append(f'❌ {account_name} exception: {str(e)[:50]}...')

	current_balance_hash = generate_balance_hash(current_balances) if current_balances else None
	if current_balance_hash:
		if last_balance_hash is None:
			balance_changed = True
			need_notify = True
			print('🔔 First run detected, will send notification with current balances')
		elif current_balance_hash != last_balance_hash:
			balance_changed = True
			need_notify = True
			print('🔔 Balance changes detected, will send notification')
		else:
			print('ℹ️ No balance changes detected')

	if balance_changed:
		for i, account in enumerate(accounts):
			account_key = f'account_{i + 1}'
			if account_key in account_check_in_details:
				detail = account_check_in_details[account_key]
				account_name = detail['name']
				account_result = format_check_in_notification(detail)
				if not any(account_name in item for item in notification_content):
					notification_content.append(account_result)

	if current_balance_hash:
		save_balance_hash(current_balance_hash)

	if need_notify and notification_content:
		summary = [
			'📊 Check-in result statistics:',
			f'✅ Success: {success_count}/{total_count}',
			f'❌ Failed: {total_count - success_count}/{total_count}',
		]

		if success_count == total_count:
			summary.append('🎉 All accounts check-in successful!')
		elif success_count > 0:
			summary.append('⚠️ Some accounts check-in successful')
		else:
			summary.append('❌ All accounts check-in failed')

		time_info = f'📅 Execution time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}'

		separator = '  ━━━━━━━━━━━━━━━━━'
		account_content = f'\n{separator}\n'.join(notification_content)
		account_content = f'{separator}\n{account_content}\n{separator}'
		notify_content = '\n\n'.join([time_info, account_content, '\n'.join(summary)])
		screenshot_paths = take_pending_screenshots() if is_debug_enabled() else []
		if screenshot_paths:
			github_run_id = os.getenv('GITHUB_RUN_ID', '').strip()
			github_repo = os.getenv('GITHUB_REPOSITORY', '').strip()
			screenshot_hint = f'📸 {len(screenshot_paths)} debug screenshot(s) saved'
			if github_run_id and github_repo:
				run_url = f'https://github.com/{github_repo}/actions/runs/{github_run_id}'
				screenshot_hint += f'. Download artifact `checkin-screenshots-{github_run_id}` from: {run_url}'
			else:
				screenshot_hint += ' to `checkin_screenshots/`'
			notify_content += f'\n\n{screenshot_hint}'

		print(notify_content)
		notify.push_message('AnyRouter Check-in Alert', notify_content, msg_type='text')
		print('🔔 Notification sent due to failures or balance changes')
	else:
		print('ℹ️ All accounts successful and no balance changes detected, notification skipped')

	sys.exit(0 if success_count > 0 else 1)


def run_main():
	"""运行主函数的包装函数"""
	try:
		asyncio.run(main())
	except KeyboardInterrupt:
		print('\n⚠️ Program interrupted by user')
		sys.exit(1)
	except Exception as e:
		print(f'\n❌ Error occurred during program execution: {e}')
		sys.exit(1)


if __name__ == '__main__':
	run_main()
