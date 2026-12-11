"""OAuth 2 sign-in shared by the live connectors (QuickBooks Online, Xero, Zoho Books, FreshBooks).

App credentials are per provider in site config under "books_migration_oauth", written at deploy
from AWS Secrets Manager (ctl/burn-books/oauth/<provider>), never typed into Books:

	{"quickbooks": {"client_id": "...", "client_secret": "..."}, "xero": {...}, ...}

A customer's tokens are kept on their Books Migration record in encrypted Password fields.
"""

import secrets
import time
from typing import ClassVar
from urllib.parse import urlencode

import frappe
import requests

TIMEOUT = 60
NETWORK_ERRORS = (requests.ConnectionError, requests.Timeout)


class Provider:
	key = ""
	label = ""
	authorize_url = ""
	token_url = ""
	scopes: tuple[str, ...] = ()
	extra_authorize: ClassVar[dict] = {}
	token_auth = "basic"  # "basic" sends client credentials as HTTP Basic, "body" as form fields

	def config(self) -> dict:
		return (frappe.conf.get("books_migration_oauth") or {}).get(self.key) or {}

	def configured(self) -> bool:
		cfg = self.config()
		return bool(cfg.get("client_id") and cfg.get("client_secret"))

	def scope_string(self) -> str:
		return " ".join(self.config().get("scopes") or self.scopes)

	def authorize(self, redirect_uri: str, state: str) -> str:
		params = {
			"client_id": self.config()["client_id"],
			"response_type": "code",
			"redirect_uri": redirect_uri,
			"scope": self.scope_string(),
			"state": state,
			**self.extra_authorize,
		}
		return f"{self.authorize_url}?{urlencode(params)}"

	def exchange(self, code: str, redirect_uri: str) -> dict:
		return self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

	def refresh(self, refresh_token: str) -> dict:
		return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

	def _token(self, form: dict) -> dict:
		cfg = self.config()
		auth = None
		if self.token_auth == "basic":
			auth = (cfg["client_id"], cfg["client_secret"])
		else:
			form = {**form, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"]}
		try:
			r = requests.post(
				self.token_url, data=form, auth=auth, headers={"Accept": "application/json"}, timeout=TIMEOUT
			)
		except NETWORK_ERRORS as e:
			frappe.throw(
				f"{self.label} sign-in could not be reached ({type(e).__name__}); try again in a minute."
			)
		if r.status_code >= 400:
			frappe.throw(f"{self.label} sign-in failed ({r.status_code}): {r.text[:300]}")
		token = r.json()
		token["expires_at"] = time.time() + int(token.get("expires_in") or 3600) - 60
		return token


def new_state() -> str:
	return secrets.token_urlsafe(32)


class Session:
	"""Authorized HTTP calls for one migration, refreshing and saving tokens as they rotate."""

	def __init__(self, provider: Provider, migration):
		self.provider = provider
		self.migration = migration

	def _access_token(self) -> str:
		expires = float(self.migration.token_expires_at or 0)
		if expires and expires > time.time():
			return self.migration.get_password("access_token")
		token = self.provider.refresh(self.migration.get_password("refresh_token"))
		save_tokens(self.migration, token)
		return token["access_token"]

	def get(self, url: str, params: dict | None = None, headers: dict | None = None) -> dict:
		for attempt in range(5):
			try:
				r = requests.get(
					url,
					params=params,
					headers={
						"Authorization": f"Bearer {self._access_token()}",
						"Accept": "application/json",
						**(headers or {}),
					},
					timeout=TIMEOUT,
				)
			except NETWORK_ERRORS:
				# Network blips are retried like rate limits; the last failure is reported below.
				time.sleep(min(2**attempt * 2, 30))
				continue
			if r.status_code == 429 or r.status_code >= 500:
				time.sleep(min(2**attempt * 2, 30))
				continue
			if r.status_code == 401 and attempt == 0:
				self.migration.token_expires_at = 0
				continue
			if r.status_code >= 400:
				frappe.throw(
					f"{self.provider.label} {url.rsplit('/', 1)[-1]} failed ({r.status_code}): {r.text[:300]}"
				)
			return r.json()
		frappe.throw(
			f"{self.provider.label} could not be reached or kept refusing requests; try the run again later."
		)


def save_tokens(migration, token: dict):
	migration.access_token = token["access_token"]
	if token.get("refresh_token"):
		migration.refresh_token = token["refresh_token"]
	migration.token_expires_at = token["expires_at"]
	migration.flags.ignore_permissions = True
	migration.save()
	frappe.db.commit()
