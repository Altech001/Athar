from typing import cast
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

import httpx
from starlette.datastructures import URLPath
from starlette.routing import NoMatchFound

from juz_ama.api import create_app
from juz_ama.application import SurahService
from juz_ama.domain import Surah


class SurahMetadataTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        surah = Surah(78, "An-Naba", "النبإ", "an-naba", "surahs/078-an-naba.mp3", 1024)
        service = Mock(spec=SurahService)
        service.get.return_value = surah
        service.search.return_value = [surah]
        self.app = create_app(service=cast(SurahService, service))
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
                base_url="http://testserver",
            )
        )

    async def test_metadata_without_verse_route(self) -> None:
        url_path_for = self.app.router.url_path_for

        def without_verse_route(name: str, /, **params: object) -> URLPath:
            if name == "get_surah_verses":
                raise NoMatchFound(name, params)
            return url_path_for(name, **params)

        with patch.object(self.app.router, "url_path_for", side_effect=without_verse_route):
            for path in ("/api/v1/surahs/78", "/api/v1/surahs"):
                with self.subTest(path=path):
                    response = await self.client.get(path)
                    self.assertEqual(response.status_code, 200, response.text)
                    payload = response.json()
                    metadata = payload[0] if isinstance(payload, list) else payload
                    self.assertEqual(metadata["number"], 78)
                    self.assertEqual(metadata["stream_url"], "http://testserver/api/v1/surahs/78/stream")
                    self.assertEqual(metadata["download_url"], "http://testserver/api/v1/surahs/78/download")
                    self.assertIsNone(metadata["verses_url"])

    async def test_metadata_includes_link_for_registered_verse_route(self) -> None:
        async def verses(number: int) -> dict[str, int]:
            return {"surah_number": number}

        self.app.add_api_route("/api/v1/surahs/{number}/verses", verses, name="get_surah_verses")
        response = await self.client.get("/api/v1/surahs/78")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["verses_url"], "http://testserver/api/v1/surahs/78/verses")

    async def test_surah_routes_are_versioned_and_tagged(self) -> None:
        response = await self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200, response.text)
        paths = response.json()["paths"]
        for path in ("/surahs", "/surahs/{number}", "/surahs/{number}/stream", "/surahs/{number}/download"):
            with self.subTest(path=path):
                self.assertNotIn(path, paths)
                self.assertEqual(paths[f"/api/v1{path}"]["get"]["tags"], ["Surahs"])
        self.assertEqual((await self.client.get("/surahs/78")).status_code, 404)
