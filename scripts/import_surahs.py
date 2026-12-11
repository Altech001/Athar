from __future__ import annotations

import argparse
import hashlib
import json
import sys
from base64 import b64encode
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import Connection, delete, insert, inspect
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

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
from scripts.chapters import ADDITIONAL_CHAPTERS, CHAPTERS, Chapter

if TYPE_CHECKING:
    from types_boto3_s3.client import S3Client
    from types_boto3_s3.type_defs import CompletedPartTypeDef


MULTIPART_PART_BYTES = 8 * 1024 * 1024


class ImportFailed(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Recording:
    surah: Surah
    path: Path
    sha256: str
    terms: tuple[str, ...]


def chapter_terms(chapter: Chapter, alias: str | None = None) -> tuple[str, ...]:
    arabic = search_term(chapter.arabic_name)
    terms = {arabic, arabic.removeprefix("ال")}
    for name in (chapter.name, chapter.source_name, alias):
        if name is None:
            continue
        term = search_term(name)
        terms.update((term, term.replace(" ", "")))
        article, _, remainder = term.partition(" ")
        if article in {"al", "an", "ad", "adh", "ar", "as", "ash", "at", "az"} and remainder:
            terms.add(remainder)
    return tuple(sorted(terms))


def manifest_names(path: Path) -> dict[int, str]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ImportFailed(f"Invalid JSON manifest: {path}") from error
    if not isinstance(entries, list):
        raise ImportFailed("The audio manifest must be a list of named URLs.")

    names = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not isinstance(
            entry.get("url"), str
        ):
            raise ImportFailed("Each audio manifest entry needs a name and a URL.")
        prefix, _, name = entry["name"].partition(" ")
        if len(prefix) != 3 or not prefix.isascii() or not prefix.isdecimal() or not name.strip():
            raise ImportFailed(f"Invalid numbered surah name: {entry['name']!r}")
        number = int(prefix)
        if number in names:
            raise ImportFailed(f"Duplicate surah number in the audio manifest: {number}")
        try:
            url = urlsplit(entry["url"])
        except ValueError as error:
            raise ImportFailed(f"Invalid audio URL for Surah {number}.") from error
        filename = Path(url.path).name
        if (
            url.scheme != "https"
            or not url.hostname
            or not filename.startswith(f"{prefix}-")
            or not filename.endswith(".mp3")
        ):
            raise ImportFailed(f"Invalid or mismatched audio URL for Surah {number}.")
        names[number] = name.strip()

    if set(names) != set(range(1, 115)):
        raise ImportFailed("The audio manifest must contain Surahs 1–114 exactly once.")
    return names


def prepare_recording(chapter: Chapter, path: Path, alias: str | None = None) -> Recording:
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
    return Recording(surah, path, sha256, chapter_terms(chapter, alias))


def prepare(audio_dir: Path, manifest: Path | None = None) -> list[Recording]:
    if tuple(chapter.number for chapter in CHAPTERS) != tuple(range(78, 115)):
        raise ImportFailed("The chapter manifest must contain 78–114 in order.")
    aliases = manifest_names(manifest) if manifest is not None else {}
    chapters = CHAPTERS if manifest is None else ADDITIONAL_CHAPTERS
    filenames = {
        chapter.number: chapter.filename if manifest is None else f"{chapter.number:03d}.mp3"
        for chapter in chapters
    }
    expected = set(filenames.values())
    actual = {
        path.name for path in audio_dir.iterdir() if path.is_file() and path.suffix.lower() == ".mp3"
    }
    if expected != actual:
        raise ImportFailed(
            f"MP3 filenames do not match the manifest. Missing: {sorted(expected - actual)}; "
            f"unexpected: {sorted(actual - expected)}"
        )

    return [
        prepare_recording(chapter, audio_dir / filenames[chapter.number], aliases.get(chapter.number))
        for chapter in chapters
    ]


def content_md5(data: bytes) -> str:
    return b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii")


def put_recording(
    client: S3Client, bucket: str, recording: Recording, metadata: dict[str, str]
) -> None:
    surah = recording.surah
    if surah.size_bytes <= MULTIPART_PART_BYTES:
        data = recording.path.read_bytes()
        if len(data) != surah.size_bytes or hashlib.sha256(data).hexdigest() != recording.sha256:
            raise ImportFailed(f"Recording changed during import: {recording.path.name}")
        client.put_object(
            Bucket=bucket,
            Key=surah.object_key,
            Body=data,
            ContentType="audio/mpeg",
            ContentMD5=content_md5(data),
            IfNoneMatch="*",
            Metadata=metadata,
        )
        return

    upload_id = client.create_multipart_upload(
        Bucket=bucket, Key=surah.object_key, ContentType="audio/mpeg", Metadata=metadata
    )["UploadId"]
    digest = hashlib.sha256()
    size = 0
    parts: list[CompletedPartTypeDef] = []
    try:
        with recording.path.open("rb") as source:
            while data := source.read(MULTIPART_PART_BYTES):
                size += len(data)
                digest.update(data)
                part_number = len(parts) + 1
                part = client.upload_part(
                    Bucket=bucket,
                    Key=surah.object_key,
                    UploadId=upload_id,
                    PartNumber=part_number,
                    Body=data,
                    ContentMD5=content_md5(data),
                )
                parts.append({"PartNumber": part_number, "ETag": part["ETag"]})
        if size != surah.size_bytes or digest.hexdigest() != recording.sha256:
            raise ImportFailed(f"Recording changed during import: {recording.path.name}")
        client.complete_multipart_upload(
            Bucket=bucket,
            Key=surah.object_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
            IfNoneMatch="*",
        )
    except BaseException:
        with suppress(BotoCoreError, ClientError):
            client.abort_multipart_upload(Bucket=bucket, Key=surah.object_key, UploadId=upload_id)
        raise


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
        try:
            put_recording(client, bucket, recording, metadata)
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


def initialize_catalog(connection: Connection) -> None:
    inspector = inspect(connection)
    new_catalog = not inspector.has_table(SurahRecord.__tablename__)
    CatalogBase.metadata.create_all(connection)
    if new_catalog and inspector.has_table("juz_amma_surahs"):
        connection.exec_driver_sql(
            "INSERT INTO quran_surahs (number, name, arabic_name, slug, object_key, size_bytes) "
            "SELECT number, name, arabic_name, slug, object_key, size_bytes FROM juz_amma_surahs"
        )
        connection.exec_driver_sql(
            "INSERT INTO quran_surah_search_terms (term, number) "
            "SELECT term, number FROM juz_amma_search_terms"
        )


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
        with engine.begin() as connection:
            connection.exec_driver_sql("BEGIN")
            initialize_catalog(connection)
            connection.execute(upsert)
            connection.execute(
                delete(SearchTermRecord).where(
                    SearchTermRecord.number.in_([item.surah.number for item in recordings])
                )
            )
            connection.execute(insert(SearchTermRecord).values(terms))
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload and index surah audio in chapter order.")
    parser.add_argument(
        "--manifest", type=Path, help="Import Surahs 1–77 using the numbered entries in surahs.json."
    )
    parser.add_argument("--audio-dir", type=Path, help="MP3 directory (Amma or .local/full-audio by default).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate filenames and print object keys.")
    mode.add_argument("--upload-only", action="store_true", help="Upload without updating the catalog.")
    args = parser.parse_args()

    active_object = None
    try:
        audio_dir = args.audio_dir or Path(".local/full-audio" if args.manifest else "Amma")
        recordings = prepare(audio_dir, args.manifest)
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
