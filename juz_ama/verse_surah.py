from collections.abc import Callable
from functools import partial
from threading import Lock
from time import monotonic
from typing import Any

from httpx import RequestError
from quran_foundation import QuranApiError, QuranAuthError, QuranClient, QuranHttpError
from quran_foundation.client import ApiParams, JsonBody
from quran_foundation.content_scopes import CONTENT_QURAN_READ
from quran_foundation.oauth import client_credentials

from juz_ama.application import BackendUnavailable
from juz_ama.config import ConfigError, environment, required


class _RenewingVerseClient(QuranClient):
    access_token: str | None

    def __init__(
        self,
        *,
        client_id: str,
        content_base_url: str,
        request_token: Callable[[], dict[str, Any]],
    ) -> None:
        self._request_token = request_token
        self._token_lock = Lock()
        access_token, self._renew_at = self._issue_token()
        super().__init__(
            client_id=client_id,
            access_token=access_token,
            content_base_url=content_base_url,
        )

    def _issue_token(self) -> tuple[str, float]:
        requested_at = monotonic()
        payload = self._request_token()
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise QuranAuthError("Quran Foundation did not return an access token.")

        expires_in = payload.get("expires_in")
        if type(expires_in) is int and expires_in > 0:
            return access_token, requested_at + expires_in - min(30, expires_in / 2)
        return access_token, float("inf")

    def content_request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: ApiParams | None = None,
        json: JsonBody | None = None,
    ) -> dict[str, Any]:
        with self._token_lock:
            if monotonic() >= self._renew_at:
                self.access_token, self._renew_at = self._issue_token()
        return super().content_request(path, method=method, params=params, json=json)


def create_verse_client() -> QuranClient:
    """Create a Content API client that renews app tokens when using a client secret."""
    values = environment()
    client_id = required(values, "CLIENT_ID")
    match (values.get("QURAN_ENVIRONMENT") or "prelive").strip().casefold():
        case "prelive":
            oauth2_base_url = "https://prelive-oauth2.quran.foundation"
            content_base_url = "https://apis-prelive.quran.foundation/content/api/v4"
        case "production":
            oauth2_base_url = "https://oauth2.quran.foundation"
            content_base_url = "https://apis.quran.foundation/content/api/v4"
        case _:
            raise ConfigError("Set QURAN_ENVIRONMENT to prelive or production.")

    client_secret = values.get("CLIENT_SECRET")
    if client_secret:
        return _RenewingVerseClient(
            client_id=client_id,
            content_base_url=content_base_url,
            request_token=partial(
                client_credentials,
                client_id=client_id,
                client_secret=client_secret,
                scope=values.get("QURAN_SCOPE") or CONTENT_QURAN_READ,
                oauth2_base_url=oauth2_base_url,
            ),
        )

    access_token = values.get("ACCESS_TOKEN")
    if not access_token:
        raise ConfigError("Set CLIENT_SECRET or ACCESS_TOKEN in .env or the environment.")

    return QuranClient(
        client_id=client_id,
        access_token=access_token,
        content_base_url=content_base_url,
    )


class QuranVerseSource:
    def __init__(self) -> None:
        self._client: QuranClient | None = None
        self._lock = Lock()

    def get_by_surah(self, number: int, *, page: int, per_page: int) -> dict[str, Any]:
        try:
            with self._lock:
                if self._client is None:
                    self._client = create_verse_client()
                client = self._client
            return client.get_verses_by_chapter(
                number, params={"fields": "text_uthmani", "page": page, "per_page": per_page}
            )
        except ConfigError as error:
            raise BackendUnavailable("Quran Foundation verse service is not configured") from error
        except (QuranApiError, RequestError) as error:
            if isinstance(error, QuranHttpError) and error.status_code == 404:
                raise BackendUnavailable(
                    f"Surah {number} is unavailable in the configured Quran Foundation environment"
                ) from error
            raise BackendUnavailable("Quran Foundation verse service unavailable") from error

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

