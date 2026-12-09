import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import Mock, patch

import httpx
from quran_foundation import QuranClient

from juz_ama.api import create_app
from juz_ama.application import SurahService
from juz_ama.config import ConfigError

AL_IKHLAS = (
    "قُلْ هُوَ اللَّهُ أَحَدٌ",
    "اللَّهُ الصَّمَدُ",
    "لَمْ يَلِدْ وَلَمْ يُولَدْ",
    "وَلَمْ يَكُنْ لَهُ كُفُوًا أَحَدٌ",
)


@asynccontextmanager
async def verse_api() -> AsyncGenerator[httpx.AsyncClient]:
    service = Mock(spec=SurahService)
    service.search.return_value = []
    app = create_app(service=cast(SurahService, service))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client


class VerseAssertions(IsolatedAsyncioTestCase):
    def assert_full_chapter(self, response: httpx.Response, number: int, verse_count: int) -> None:
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["surah_number"], number)
        self.assertEqual(
            [verse["verse_key"] for verse in payload["verses"]],
            [f"{number}:{verse_number}" for verse_number in range(1, verse_count + 1)],
        )
        for verse in payload["verses"]:
            text = verse.get("text_uthmani")
            self.assertTrue(isinstance(text, str) and text.strip(), verse["verse_key"])
        self.assertEqual(payload["pagination"]["total_records"], verse_count)
        self.assertIsNone(payload["pagination"]["next_page"])


class VerseRouteTests(VerseAssertions):
    async def asyncSetUp(self) -> None:
        self.provider_status = 200
        provider = self.enterContext(
            QuranClient(
                client_id="test-client",
                access_token="test-token",
                content_base_url="https://quran.test/content/api/v4",
                transport=httpx.MockTransport(self.provider_response),
            )
        )
        self.create_provider = self.enterContext(
            patch("juz_ama.verse_surah.create_verse_client", return_value=provider)
        )
        self.api = await self.enterAsyncContext(verse_api())

    def provider_response(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, "/content/api/v4/verses/by_chapter/112")
        self.assertEqual(request.headers["x-auth-token"], "test-token")
        self.assertEqual(request.url.params["fields"], "text_uthmani")
        self.assertEqual(request.url.params["translations"], "131")
        if self.provider_status != 200:
            return httpx.Response(self.provider_status, json={"message": "private upstream detail"})

        page = int(request.url.params["page"])
        per_page = int(request.url.params["per_page"])
        start = (page - 1) * per_page
        total_pages = (len(AL_IKHLAS) + per_page - 1) // per_page
        return httpx.Response(200, json={
            "verses": [
                {"verse_key": f"112:{number}", "verse_number": number, "text_uthmani": text}
                for number, text in enumerate(AL_IKHLAS[start:start + per_page], start=start + 1)
            ],
            "pagination": {
                "per_page": per_page,
                "current_page": page,
                "next_page": page + 1 if page < total_pages else None,
                "total_pages": total_pages,
                "total_records": len(AL_IKHLAS),
            },
        })

    async def test_lists_al_ikhlas_for_both_page_sizes(self) -> None:
        for per_page in (50, 5):
            with self.subTest(per_page=per_page):
                response = await self.api.get(
                    "/api/v1/surahs/112/verses", params={"page": 1, "per_page": per_page}
                )
                self.assert_full_chapter(response, 112, 4)
                self.assertEqual(response.json()["pagination"]["per_page"], per_page)
        self.create_provider.assert_called_once()

    async def test_follows_next_page(self) -> None:
        first = await self.api.get("/api/v1/surahs/112/verses", params={"per_page": 2})
        self.assertEqual(first.status_code, 200, first.text)
        first_page = first.json()
        self.assertEqual(first_page["pagination"]["next_page"], 2)
        self.assertEqual([verse["verse_key"] for verse in first_page["verses"]], ["112:1", "112:2"])

        second = await self.api.get(
            "/api/v1/surahs/112/verses",
            params={"page": first_page["pagination"]["next_page"], "per_page": 2},
        )
        self.assertEqual(second.status_code, 200, second.text)
        second_page = second.json()
        self.assertIsNone(second_page["pagination"]["next_page"])
        self.assertEqual([verse["verse_key"] for verse in second_page["verses"]], ["112:3", "112:4"])

    async def test_rejects_invalid_inputs_without_upstream_calls(self) -> None:
        for path in (
            "/api/v1/surahs/0/verses",
            "/api/v1/surahs/115/verses",
            "/api/v1/surahs/112/verses?page=0",
            "/api/v1/surahs/112/verses?per_page=51",
        ):
            with self.subTest(path=path):
                self.assertEqual((await self.api.get(path)).status_code, 422)
        self.create_provider.assert_not_called()

    async def test_reports_chapter_missing_from_provider(self) -> None:
        self.provider_status = 404
        response = await self.api.get("/api/v1/surahs/112/verses")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {
            "detail": "Surah 112 is unavailable in the configured Quran Foundation environment",
        })

    async def test_other_provider_errors_do_not_expose_upstream_detail(self) -> None:
        self.provider_status = 403
        response = await self.api.get("/api/v1/surahs/112/verses")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Quran Foundation verse service unavailable"})

    async def test_missing_configuration_does_not_break_catalog(self) -> None:
        self.create_provider.side_effect = ConfigError("credentials are missing")
        self.assertEqual((await self.api.get("/api/v1/surahs")).status_code, 200)
        self.create_provider.assert_not_called()
        response = await self.api.get("/api/v1/surahs/112/verses")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Quran Foundation verse service is not configured"})


@skipUnless(os.environ.get("RUN_QURAN_LIVE_TESTS") == "1", "live Quran Foundation tests are opt-in")
class LiveVerseRouteTests(VerseAssertions):
    async def test_lists_al_fatihah(self) -> None:
        async with verse_api() as client:
            self.assert_full_chapter(await client.get("/api/v1/surahs/1/verses"), 1, 7)

    async def test_lists_al_ikhlas_for_both_page_sizes(self) -> None:
        async with verse_api() as client:
            for per_page in (50, 5):
                with self.subTest(per_page=per_page):
                    response = await client.get(
                        "/api/v1/surahs/112/verses", params={"page": 1, "per_page": per_page}
                    )
                    self.assert_full_chapter(response, 112, 4)
