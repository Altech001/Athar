# Juz 'Amma Audio API- Sheikh Noreen Tribute.

A public, read-only FastAPI backend for Quran audio (Surahs 1–114) and optional
verse text. Users can search the audio catalog, stream recordings
with seeking, or download MP3s for offline playback. R2, Turso, and Quran
Foundation credentials are used only on the server.

## Setup and Import

From the project root, run `uv sync --locked` with Python 3.13. Use the existing
`.env` or `.env.example` as a reference for a new environment. Keep `DB_URI` set
to your Turso libSQL URL and set `TURSO_AUTH_TOKEN` to a database token with write
access for the import. `STORAGE_PROVIDER=s3` and `STORAGE_PROVIDER=r2` both use the
configured Cloudflare R2 endpoint.

```sh
uv run --locked python -m scripts.import_surahs --dry-run
uv run --locked python -m scripts.import_surahs
```

The CLI checks the 37 filenames in `Amma/` before uploading them in chapter order,
from `surahs/078-an-naba.mp3` through `surahs/114-an-nas.mp3`. Chapter numbers and
display names follow [Quran Foundation chapter metadata](https://api.quran.com/api/v4/chapters?language=en).
Matching objects are verified and reused; conflicting objects are never overwritten.
Once all objects are verified, the CLI updates the catalog and its name search index
in one SQLAlchemy transaction. Use `--upload-only` to stage audio without a database token,
or `--audio-dir` to point to a different directory containing the same recordings.

### Import Surahs 1–77

`scripts/surahs.json` lists all 114 chapters. To add audio outside `Amma/`, stage
Sheikh Noreen's Al-Duri via Abu 'Amr MP3s as `001.mp3` through `077.mp3` in
`.local/full-audio/`. [MP3 Quran's reciter catalog](https://www.mp3quran.net/api/v3/reciters?language=eng)
lists this narration if the Quran Central URLs in the manifest are unavailable.

```sh
uv run --locked python -m scripts.import_surahs --manifest scripts/surahs.json --dry-run
uv run --locked python -m scripts.import_surahs --manifest scripts/surahs.json
```

This mode only uploads or verifies Surahs 1–77. The importer creates `quran_surahs`
and `quran_surah_search_terms` and copies existing Amma rows and search terms on
first import. It leaves the legacy tables in place for older deployments. For an
empty database, also run the default `Amma/` import before starting the updated API.

## Run the API

```sh
uv run --locked uvicorn main:app --reload
```

Open `/docs` for interactive API documentation. For production, run without
`--reload` and give the API read-only R2 credentials and a read-only Turso token.
Keep write-capable credentials limited to the separate importer.

For local development without a Turso token, use a local SQLite catalog while
still reading audio from R2. The environment override does not edit `.env`.

```sh
mkdir -p .local
DB_URI=.local/catalog.sqlite3 uv run --locked python -m scripts.import_surahs
DB_URI=.local/catalog.sqlite3 uv run --locked uvicorn main:app --reload
```

## Public Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/surahs` | List surahs in ascending chapter order. Optional `q` finds a chapter number, Arabic name, or transliterated name/alias by prefix. |
| GET | `/api/v1/surahs/{number}` | Fetch one catalog entry and its playback, download, and verse URLs. |
| GET | `/api/v1/surahs/{number}/verses` | When enabled, fetch Arabic verses and translation for Quran surah numbers 1–114. |
| GET, HEAD | `/api/v1/surahs/{number}/stream` | Play an MP3 inline. Single-byte-range requests support seeking. |
| GET, HEAD | `/api/v1/surahs/{number}/download` | Download an MP3 attachment with a numbered filename. Byte ranges support resuming. |

```sh
curl -fsS 'http://127.0.0.1:8000/api/v1/surahs?q=ikhlas'
curl -fsS -H 'Range: bytes=0-1023' 'http://127.0.0.1:8000/api/v1/surahs/78/stream' -o sample.mp3
curl -fOJ 'http://127.0.0.1:8000/api/v1/surahs/78/download'
```

For offline playback, the client saves the download and plays the local MP3 when
offline. There is no public upload endpoint.

## Verse Lookups

Search `/api/v1/surahs?q=ikhlas` to get `number: 112` and the `verses_url` for Al-Ikhlas.
When the verse route is disabled, `verses_url` is `null` and the audio links remain available.
If you already know the surah number, call the verse route directly, even for a
surah outside the audio catalog. Verse responses include `surah_number`, `verses`,
and `pagination`. See [Verse Lookups](surah_verse.md) for credentials and paging.

## Architecture

`juz_ama/domain.py` holds the chapter and audio types. `juz_ama/application.py`
defines the read-only catalog and audio interfaces used by the service.
`juz_ama/database.py` maps the full audio catalog with the SQLAlchemy ORM and
uses libSQL for Turso or SQLite locally. `juz_ama/api.py` wires the catalog, R2,
and Quran Foundation adapters to HTTP routes. Only the standalone
`scripts/import_surahs.py` CLI writes storage or catalog data.

## Tests

Run the offline verse-route tests from the project root:

```sh
uv run --locked python -m unittest discover -s tests -v
```

Before rollout, run the live checks with the Quran Foundation settings you will
deploy. They do not need a running server, R2, or a database:

```sh
RUN_QURAN_LIVE_TESTS=1 uv run --locked python -m unittest tests.test_verses.LiveVerseRouteTests -v
```

The prelive environment can have a limited chapter catalog. For a full catalog,
use production credentials with `QURAN_ENVIRONMENT=production` and confirm the
live checks pass before deploying.

## Type Checking

Run `uv run --locked pyrefly check` to type-check the API, importer, and shared code.
For an unavoidable third-party typing issue, use `# pyrefly: ignore[error-code]`
on the affected line rather than disabling checks for the whole file.
# Athar
