"""Thin client for the EpiDash FastAPI backend."""
from __future__ import annotations
import os
import requests

BASE_URL = os.getenv("EPIDASH_API_URL", "http://127.0.0.1:8000")


class ApiError(Exception):
    def __init__(self, status: int, message: str, request_id: str = ""):
        super().__init__(message)
        self.status, self.message, self.request_id = status, message, request_id


class Api:
    def __init__(self, token: str | None = None):
        self.token = token

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _req(self, method: str, path: str, raw: bool = False, **kw):
        try:
            r = requests.request(method, BASE_URL + path, headers={**self._headers(), **kw.pop("headers", {})}, timeout=120, **kw)
        except requests.ConnectionError:
            raise ApiError(0, f"Cannot reach the EpiDash API at {BASE_URL}. Is the backend running? (uvicorn backend.main:app --port 8000)")
        if r.status_code >= 400:
            try:
                j = r.json()
                raise ApiError(r.status_code, j.get("detail") or j["error"]["message"], j.get("error", {}).get("request_id", ""))
            except ValueError:
                raise ApiError(r.status_code, r.text[:200])
        return r.content if raw else r.json()

    def get(self, path, **params):
        return self._req("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path, json=None, **kw):
        return self._req("POST", path, json=json, **kw)

    def put(self, path, json=None):
        return self._req("PUT", path, json=json)

    def patch(self, path, json=None):
        return self._req("PATCH", path, json=json)

    def download(self, path, **params):
        return self._req("GET", path, raw=True, params={k: v for k, v in params.items() if v is not None})
