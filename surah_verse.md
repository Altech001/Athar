# Quran Foundation Verse Lookups

Set `CLIENT_ID` and `CLIENT_SECRET` in `.env` or the server environment. You do
not need to set `ACCESS_TOKEN`. Creating the client requests an application token
and keeps it in memory without writing to `.env`. During lookups, the client
requests a replacement shortly before the lifetime reported by OAuth runs out.

If you only have an application token, set `ACCESS_TOKEN` and leave
`CLIENT_SECRET` unset. A token supplied this way cannot be renewed automatically.
Keep credentials on the server and out of version control.

`QURAN_ENVIRONMENT` defaults to `prelive`. Set it to `production` only if your
credentials are for production. The token and Content API must use the same
environment. `QURAN_SCOPE` defaults to `content.quran.read`; if your credentials
use a different grant (such as `content` or `content.read`), set it accordingly.
If your account requires a separate translation permission, include
`content.translations.read` in the space-separated scope value.

## HTTP Endpoint

When enabled, `GET /api/v1/surahs/{number}/verses` accepts Quran surah numbers
1–114. For example, `/api/v1/surahs/112/verses` requests the verses of Al-Ikhlas
with `verse_key`, `text_uthmani` (Arabic), and translation 131 from the provider.
The response includes `surah_number: 112` when the chapter is available.
The server obtains the access token on the first verse request. Clients do not
send credentials, and audio routes do not use the Quran Foundation service.

The route defaults to `page=1` and `per_page=50`. For longer surahs, pass
`?page=2&per_page=50` or use the page number in `pagination.next_page`; `null`
means the chapter has no more pages.

A 503 saying the surah is unavailable in the configured Quran Foundation
environment means the provider returned 404 for that chapter. Prelive may not
have every surah. See the [live rollout checks](README.md#tests) before deploying.

## Python SDK

From the project root, look up the first verse of Surah An-Naba:

```sh
uv run --locked python - <<'PY'
from pprint import pprint

from juz_ama.verse_surah import create_verse_client

with create_verse_client() as client:
    pprint(client.get_verse_by_key("78:1", params={"fields": "text_uthmani"})["verse"])
PY
```

Use the same client for other SDK helpers:

```python
from juz_ama.verse_surah import create_verse_client

with create_verse_client() as client:
    verse = client.get_verse_by_key("2:255", translations="131")
    verse_range = client.get_verses_by_range("1:1", "1:7", translations="131")
    chapter = client.get_verses_by_chapter(1, words=True)
    page = client.get_verses_by_page(1)
    random_verse = client.get_random_verse()
```

The SDK also supports lookups by juz, hizb, rub, manzil, and ruku. For paginated
responses, use `params={"page": next_page}` with the value from `pagination.next_page`.

- [Verses by chapter](https://api-docs.quran.foundation/docs/content_apis_versioned/4.0.0/verses-by-chapter-number/)
- [Verses by key](https://api-docs.quran.foundation/docs/content_apis_versioned/4.0.0/verses-by-verse-key/)
- [Verses by range](https://api-docs.quran.foundation/docs/content_apis_versioned/4.0.0/verses-by-range/)
