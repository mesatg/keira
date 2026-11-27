import json
import time
from datetime import datetime
from pathlib import Path

import httpx

from keira.config import IG_API_VERSION, IG_BASE, Settings


class InstagramError(Exception):
    pass


class InstagramGateway:
    """The only place that talks to the Instagram Graph API. Never echoes the access token."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self._token_file = Path(settings.data_dir) / "secrets" / "ig_token.json"
        if not settings.ig_access_token and not self._file_token():
            raise InstagramError("IG_ACCESS_TOKEN is not set (put it in .env)")
        if not settings.ig_user_id:
            raise InstagramError("IG_USER_ID is not set (put it in .env)")
        self._env_token = settings.ig_access_token
        self._user_id = settings.ig_user_id
        self._client = client or httpx.Client(timeout=30)

    def _file_token(self) -> str | None:
        """Token written by the weekly refresh job; it wins over the (older) env token."""
        try:
            body = json.loads(self._token_file.read_text(encoding="utf-8"))
            token = body.get("access_token")
        except (OSError, ValueError, AttributeError):
            return None
        return token if isinstance(token, str) and token else None

    def _request(
        self, method: str, path: str, *, params: dict | None = None, data: dict | None = None
    ) -> dict:
        query = {**(params or {}), "access_token": self._file_token() or self._env_token}
        try:
            resp = self._client.request(method, f"{IG_BASE}/{path}", params=query, data=data, timeout=30)
        except httpx.HTTPError as e:
            # Exception text can embed the URL (and so the token); report only the type.
            raise InstagramError(f"Instagram request failed: {type(e).__name__}") from None
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if not resp.is_success:
            error = body.get("error") if isinstance(body, dict) else None
            message = error.get("message") if isinstance(error, dict) else None
            raise InstagramError(f"Instagram API {resp.status_code}: {message or 'request failed'}")
        return body

    @staticmethod
    def _versioned(path: str) -> str:
        return f"{IG_API_VERSION}/{path}"

    @staticmethod
    def _media_id(body: object, what: str) -> str:
        media_id = body.get("id") if isinstance(body, dict) else None
        if not media_id:
            raise InstagramError(f"Unexpected {what} response")
        return str(media_id)

    def _create(self, data: dict) -> str:
        body = self._request("POST", self._versioned(f"{self._user_id}/media"), data=data)
        return self._media_id(body, "media container")

    def create_story(self, image_url: str) -> str:
        return self._create({"image_url": image_url, "media_type": "STORIES", "is_ai_generated": "true"})

    def create_image(self, image_url: str, *, carousel_item: bool) -> str:
        if carousel_item:
            return self._create({"image_url": image_url, "is_carousel_item": "true"})
        return self._create({"image_url": image_url, "is_ai_generated": "true"})

    def create_carousel(self, children: list[str], caption: str) -> str:
        return self._create(
            {
                "media_type": "CAROUSEL",
                "children": ",".join(children),
                "caption": caption,
                "is_ai_generated": "true",
            }
        )

    def wait_finished(self, container_id: str, *, tries: int = 10, delay_s: float = 3.0) -> None:
        status = None
        for attempt in range(tries):
            body = self._request("GET", self._versioned(container_id), params={"fields": "status_code"})
            status = body.get("status_code") if isinstance(body, dict) else None
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise InstagramError(f"Container {container_id} ended with status {status}")
            if attempt < tries - 1:
                time.sleep(delay_s)
        raise InstagramError(
            f"Container {container_id} not finished after {tries} tries (last status {status})"
        )

    def publish(self, container_id: str) -> str:
        body = self._request(
            "POST", self._versioned(f"{self._user_id}/media_publish"), data={"creation_id": container_id}
        )
        return self._media_id(body, "media_publish")

    def publishing_usage(self) -> tuple[int, int]:
        body = self._request(
            "GET",
            self._versioned(f"{self._user_id}/content_publishing_limit"),
            params={"fields": "quota_usage,config"},
        )
        try:
            entry = body["data"][0]
            return int(entry["quota_usage"]), int(entry["config"]["quota_total"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise InstagramError("Unexpected content_publishing_limit response") from None

    def live_stories(self) -> list[tuple[str, datetime]]:
        """(id, publish time) of the account's stories that are live now, posted by any app."""
        body = self._request("GET", self._versioned(f"{self._user_id}/stories"), params={"fields": "id,timestamp"})
        try:
            return [
                (str(m["id"]), datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z"))
                for m in body.get("data", [])
            ]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise InstagramError("Unexpected stories response") from None

    def recent_media(self, since: datetime) -> list[dict]:
        """Feed posts and reels (not stories) published since `since`, newest first, with like/comment counts."""
        body = self._request(
            "GET",
            self._versioned(f"{self._user_id}/media"),
            params={"fields": "id,media_type,media_product_type,timestamp,permalink,like_count,comments_count",
                    "limit": 50},
        )
        out = []
        try:
            for m in body.get("data", []):
                ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                if ts >= since:
                    out.append({**m, "timestamp": ts})
        except (KeyError, TypeError, ValueError, AttributeError):
            raise InstagramError("Unexpected media response") from None
        return out

    def media_insights(self, media_id: str, metrics: tuple[str, ...]) -> dict[str, int]:
        body = self._request(
            "GET", self._versioned(f"{media_id}/insights"), params={"metric": ",".join(metrics)}
        )
        try:
            return {m["name"]: int(m["values"][0]["value"]) for m in body["data"]}
        except (KeyError, IndexError, TypeError, ValueError):
            raise InstagramError("Unexpected insights response") from None

    def refresh_token(self) -> tuple[str, int]:
        body = self._request("GET", "refresh_access_token", params={"grant_type": "ig_refresh_token"})
        try:
            return body["access_token"], int(body["expires_in"])
        except (KeyError, TypeError, ValueError):
            raise InstagramError("Unexpected refresh_access_token response") from None
