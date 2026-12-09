from __future__ import annotations

import argparse
import hashlib
import sys
from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import delete, insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from juz_ama.config import ConfigError, DatabaseConfig, R2Config, environment
from juz_ama.database import (
    DATABASE_ERRORS,
    CatalogBase,
    SearchTermRecord,
    SurahRecord,
    catalog_engine,
)
from juz_ama.domain import Surah, search_term
from juz_ama.storage import r2_client
from scripts.chapters import CHAPTERS, Chapter

if TYPE_CHECKING:
    from types_boto3_s3.client import S3Client


class ImportFailed(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Recording:
    surah: Surah
    path: Path
    sha256: str
    terms: tuple[str, ...]


def chapter_terms(chapter: Chapter) -> tuple[str, ...]:
    arabic = search_term(chapter.arabic_name)
    terms = {arabic, arabic.removeprefix("ال")}
    for name in (chapter.name, chapter.source_name or chapter.name):
        term = search_term(name)
        terms.update((term, term.replace(" ", "")))
        article, _, remainder = term.partition(" ")
        if article in {"al", "an", "ad", "ash", "at", "az"} and remainder:
            terms.add(remainder)
    return tuple(sorted(terms))


def prepare(audio_dir: Path) -> list[Recording]:
    if tuple(chapter.number for chapter in CHAPTERS) != tuple(range(78, 115)):
        raise ImportFailed("The chapter manifest must contain 78–114 in order.")
    expected = {chapter.filename for chapter in CHAPTERS}
    actual = {
        path.name for path in audio_dir.iterdir() if path.is_file() and path.suffix.lower() == ".mp3"
    }
    if expected != actual:
        raise ImportFailed(
            f"MP3 filenames do not match the manifest. Missing: {sorted(expected - actual)}; "
            f"unexpected: {sorted(actual - expected)}"
        )

    recordings = []
    for chapter in CHAPTERS:
        path = audio_dir / chapter.filename
        size = path.stat().st_size
        if not size:
            raise ImportFailed(f"Empty recording: {path.name}")
        with path.open("rb") as source:
            sha256 = hashlib.file_digest(source, "sha256").hexdigest()
        slug = search_term(chapter.name).replace(" ", "-")
        surah = Surah(
            chapter.number,
            chapter.name,
            chapter.arabic_name,
            slug,
            f"surahs/{chapter.number:03d}-{slug}.mp3",
            size,
        )
        recordings.append(Recording(surah, path, sha256, chapter_terms(chapter)))
    return recordings


def upload(client: S3Client, bucket: str, recording: Recording) -> str:
    surah = recording.surah
    metadata = {
        "sha256": recording.sha256,
        "surah-number": str(surah.number),
        "surah-name": surah.name,
    }
    result = "verified existing"
    try:
        head = client.head_object(Bucket=bucket, Key=surah.object_key)
    except ClientError as error:
        if error.response["Error"]["Code"] not in {"404", "NotFound", "NoSuchKey"}:
            raise
        data = recording.path.read_bytes()
        if len(data) != surah.size_bytes or hashlib.sha256(data).hexdigest() != recording.sha256:
            raise ImportFailed(f"Recording changed during import: {recording.path.name}")
        try:
            client.put_object(
                Bucket=bucket,
                Key=surah.object_key,
                Body=data,
                ContentType="audio/mpeg",
                ContentMD5=b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii"),
                IfNoneMatch="*",
                Metadata=metadata,
            )
            result = "uploaded and verified"
        except ClientError as conflict:
            if conflict.response["Error"]["Code"] not in {"412", "PreconditionFailed"}:
                raise
        head = client.head_object(Bucket=bucket, Key=surah.object_key)

    if (
        head["ContentLength"] != surah.size_bytes
        or head.get("ContentType") != "audio/mpeg"
        or any(head.get("Metadata", {}).get(key) != value for key, value in metadata.items())
    ):
        raise ImportFailed(f"Object does not match the recording: {surah.object_key}; not overwriting.")
    return result


def write_catalog(database: DatabaseConfig, recordings: list[Recording]) -> None:
    rows = [
        {
            "number": item.surah.number,
            "name": item.surah.name,
            "arabic_name": item.surah.arabic_name,
            "slug": item.surah.slug,
            "object_key": item.surah.object_key,
            "size_bytes": item.surah.size_bytes,
        }
        for item in recordings
    ]
    terms = [
        {"term": term, "number": item.surah.number} for item in recordings for term in item.terms
    ]
    upsert = sqlite_insert(SurahRecord).values(rows)
    upsert = upsert.on_conflict_do_update(
        index_elements=[SurahRecord.number],
        set_={
            "name": upsert.excluded.name,
            "arabic_name": upsert.excluded.arabic_name,
            "slug": upsert.excluded.slug,
            "object_key": upsert.excluded.object_key,
            "size_bytes": upsert.excluded.size_bytes,
        },
    )

    engine = catalog_engine(database, read_only=False)
    try:
        CatalogBase.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            session.execute(upsert)
            session.execute(delete(SearchTermRecord))
            session.execute(insert(SearchTermRecord).values(terms))
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload and index Surahs 78–114 in chapter order.")
    parser.add_argument("--audio-dir", type=Path, default=Path("Amma"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate filenames and print object keys.")
    mode.add_argument("--upload-only", action="store_true", help="Upload without updating the catalog.")
    args = parser.parse_args()

    active_object = None
    try:
        recordings = prepare(args.audio_dir)
        if args.dry_run:
            for recording in recordings:
                print(f"{recording.path.name} -> {recording.surah.object_key}")
            return 0

        values = environment()
        database = None if args.upload_only else DatabaseConfig.from_env(values)
        storage = R2Config.from_env(values)
        with closing(r2_client(storage)) as client:
            for recording in recordings:
                active_object = recording.surah.object_key
                result = upload(client, storage.bucket, recording)
                print(f"{active_object}: {result}", flush=True)

        if database is not None:
            write_catalog(database, recordings)
            target = "Turso" if database.remote else "local SQLite"
            print(f"Indexed {len(recordings)} surahs in {target}.")
    except (ConfigError, ImportFailed, OSError) as error:
        print(f"Import failed: {error}", file=sys.stderr)
        return 1
    except ClientError as error:
        print(
            f"Import failed at {active_object}: R2 {error.operation_name} "
            f"returned {error.response['Error']['Code']}.",
            file=sys.stderr,
        )
        return 1
    except BotoCoreError as error:
        print(
            f"Import failed at {active_object}: R2 request failed ({type(error).__name__}).",
            file=sys.stderr,
        )
        return 1
    except DATABASE_ERRORS:
        print(
            "Import failed: could not write the catalog. Check the database URL and write permissions.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
