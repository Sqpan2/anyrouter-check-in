#!/usr/bin/env python3
"""Linxi、ChatflowsAI 和轻享AI 等 sub2api 站点的 API 登录与签到。"""

import math

import httpx

from utils.config import AccountConfig, ProviderConfig
from utils.proxy import get_proxy_server


def request_data(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
	"""读取 sub2api code/data 响应，避免将令牌或服务端原始响应写入日志。"""
	response = client.request(method, path, **kwargs)
	if response.status_code != 200:
		raise ValueError(f'{path}: HTTP {response.status_code}')
	try:
		payload = response.json()
	except ValueError:
		raise ValueError(f'{path}: response is not JSON') from None
	data = payload.get('data') if isinstance(payload, dict) else None
	if (
		not isinstance(payload, dict)
		or type(payload.get('code')) is not int
		or payload['code'] != 0
		or not isinstance(data, dict)
	):
		raise ValueError(f'{path}: API rejected request or returned invalid data')
	return data


def read_amount(value) -> float:
	"""校验接口金额；sub2api 金额直接以美元表示，不使用 NewAPI 的额度换算。"""
	if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
		raise ValueError('Invalid balance or reward amount')
	return float(value)


def get_user_info(client: httpx.Client, provider: ProviderConfig) -> dict:
	"""按协议读取单余额或余额池；接口未提供累计消耗时保留未知状态。"""
	data = request_data(client, 'GET', provider.user_info_path)
	paid = read_amount(data.get('balance'))
	if provider.sub2api_protocol in ('single_balance', 'chatflows'):
		return {
			'success': True,
			'type': 'sub2api',
			'quota': paid,
			'used_quota': None,
			'paid_balance': paid,
			'display': f'💰 余额: ${paid:.2f}',
		}
	free = read_amount(data.get('free_balance'))
	return {
		'success': True,
		'type': 'sub2api',
		'quota': paid + free,
		'used_quota': None,
		'paid_balance': paid,
		'free_balance': free,
		'display': f'💰 普通余额: ${paid:.2f} | 免费余额: ${free:.2f}',
	}


def get_check_in_status(client: httpx.Client, provider: ProviderConfig) -> dict:
	"""读取并校验当日签到状态，未知状态不能触发签到。"""
	status = request_data(client, 'GET', provider.sign_in_status_path)
	if provider.sub2api_protocol == 'chatflows':
		if (
			not isinstance(status.get('can_checkin'), bool)
			or not isinstance(status.get('checked_in'), bool)
			or status['can_checkin'] == status['checked_in']
		):
			raise ValueError('Invalid ChatflowsAI check-in status')
		return {**status, 'enabled': True, 'checked_in_today': status['checked_in']}
	if not isinstance(status.get('enabled'), bool) or not isinstance(status.get('checked_in_today'), bool):
		raise ValueError('Invalid check-in status')
	return status


def run_check_in(
	account: AccountConfig, account_name: str, provider: ProviderConfig
) -> tuple[bool, dict | None, dict | None]:
	"""使用令牌或邮箱密码签到一次，并用状态回读确认结果，不重试提交。"""
	before = None
	try:
		if provider.sub2api_protocol not in ('balance_pool', 'single_balance', 'chatflows'):
			raise ValueError('Unsupported sub2api protocol')
		proxy = get_proxy_server(use_proxy=provider.use_proxy)
		if provider.use_proxy and not proxy:
			print(f'⚠️ {account_name}: Provider requires proxy but CHECKIN_PROXY_URL is not set')
		with httpx.Client(
			base_url=provider.domain,
			timeout=30.0,
			proxy=proxy,
			headers={'Accept': 'application/json'},
		) as client:
			token = account.access_token
			if not token:
				if not account.has_login_credentials():
					raise ValueError('sub2api requires email/password or access_token; session cookies are unsupported')
				login = request_data(
					client,
					'POST',
					provider.login_api_path,
					json={'email': account.email, 'password': account.password},
				)
				token = login.get('access_token')
			if not isinstance(token, str) or not token.strip():
				raise ValueError('Login did not return an access token; check CAPTCHA or two-factor requirements')
			client.headers['Authorization'] = f'Bearer {token.strip()}'
			before = get_user_info(client, provider)
			print(f'ℹ️ {account_name}: {before["display"]}')
			status = get_check_in_status(client, provider)
			already_checked = status['checked_in_today']
			reward = 0.0 if already_checked else None
			pool = None
			if not already_checked:
				if not status['enabled']:
					raise ValueError('Check-in feature is disabled')
				captcha_required = status.get('turnstile_required')
				if captcha_required is not False and (
					provider.sub2api_protocol == 'balance_pool' or captcha_required is not None
				):
					raise ValueError(
						'Check-in requires CAPTCHA or its requirement is unknown; complete it on the website'
					)
				if not provider.sign_in_path:
					raise ValueError('sub2api requires sign_in_path')
				try:
					# 两个单余额协议的原生页面提交空请求；余额池协议需要空验证码字段。
					kwargs = {'json': {'turnstile_token': ''}} if provider.sub2api_protocol == 'balance_pool' else {}  # nosec B105
					result = request_data(client, 'POST', provider.sign_in_path, **kwargs)
				except (httpx.HTTPError, ValueError):
					# 请求可能已送达，回读状态确认；禁止盲目重试签到。
					result = {}
				verified = get_check_in_status(client, provider)
				if not verified['checked_in_today']:
					raise ValueError('Check-in was not confirmed by status readback')
				already_checked = result.get('already_checked_in') is True
				pool = result.get('today_pool') if provider.sub2api_protocol == 'balance_pool' else 'paid'
				if already_checked:
					reward = 0.0
				elif (
					result.get('already_checked_in') is False or provider.sub2api_protocol == 'chatflows'
				) and pool in (
					'free',
					'paid',
				):
					amount = result.get('amount' if provider.sub2api_protocol == 'chatflows' else 'reward_amount')
					if isinstance(amount, (int, float)) and not isinstance(amount, bool):
						if math.isfinite(amount) and amount >= 0:
							reward = float(amount)
			after = get_user_info(client, provider)
			after.update(check_in_reward=reward, reward_pool=pool, already_checked_in=already_checked)
			message = 'Already checked in today' if already_checked else 'Check-in confirmed'
			print(f'✅ {account_name}: {message}')
			return True, before, after
	except (httpx.HTTPError, ValueError) as error:
		# HTTP 异常可能携带 URL 参数；只记录类型，凭据永不写入日志。
		message = str(error) if isinstance(error, ValueError) else type(error).__name__
		print(f'❌ {account_name}: sub2api check-in failed - {message}')
		return False, before, {'success': False, 'error': message}


def format_check_in_notification(name: str, before: dict, after: dict) -> str:
	"""按余额池显示签到结果，使用服务端奖励，避免将余额差误认为奖励。"""
	if 'free_balance' in after:
		lines = [
			f'📝 {name}',
			f'  签到前: 普通余额 ${before["paid_balance"]:.2f} | 免费余额 ${before["free_balance"]:.2f}',
			f'  签到后: 普通余额 ${after["paid_balance"]:.2f} | 免费余额 ${after["free_balance"]:.2f}',
		]
	else:
		lines = [
			f'📝 {name}',
			'  ━━━━━━━━━━━━━━━━━',
			f'  签到前: 余额 ${before["paid_balance"]:.2f}',
			f'  签到后: 余额 ${after["paid_balance"]:.2f}',
			'  ━━━━━━━━━━━━━━━━━',
		]
	if after['already_checked_in']:
		lines.append('  今日已签到')
	elif after['check_in_reward'] is not None:
		if 'free_balance' in after:
			pool = '免费余额' if after['reward_pool'] == 'free' else '普通余额'
			lines.append(f'  签到获得: +${after["check_in_reward"]:.2f}（{pool}）')
	else:
		lines.append('  签到状态已确认，奖励金额未返回')
	return '\n'.join(lines)
