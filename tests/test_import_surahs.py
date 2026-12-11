import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from sqlalchemy.exc import IntegrityError

from juz_ama.config import DatabaseConfig
from juz_ama.database import SQLAlchemySurahCatalog, catalog_engine
from scripts.chapters import ADDITIONAL_CHAPTERS, CHAPTERS
from scripts.import_surahs import ImportFailed, manifest_names, prepare, put_recording, upload, write_catalog


class SurahImportTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.audio = root / "audio"
        self.audio.mkdir()
        self.manifest = root / "surahs.json"
        self.database = DatabaseConfig(str(root / "catalog.sqlite3"))
        self.entries = [
            {
                "name": f"{chapter.number:03d} {chapter.name if chapter.number != 3 else 'Aal-E-Imran'}",
                "url": f"https://example.com/{chapter.number:03d}-surah.mp3",
            }
            for chapter in ADDITIONAL_CHAPTERS + CHAPTERS
        ]
        self.manifest.write_text(json.dumps(self.entries), encoding="utf-8")
        for number in range(1, 78):
            (self.audio / f"{number:03d}.mp3").write_bytes(b"sample recording")

    def create_legacy_catalog(self) -> None:
        with closing(sqlite3.connect(self.database.uri)) as connection, connection:
            connection.executescript("""
                CREATE TABLE juz_amma_surahs (
                    number INTEGER PRIMARY KEY CHECK (number BETWEEN 78 AND 114),
                    name TEXT NOT NULL,
                    arabic_name TEXT NOT NULL,
                    slug TEXT NOT NULL UNIQUE,
                    object_key TEXT NOT NULL UNIQUE,
                    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0)
                );
                CREATE TABLE juz_amma_search_terms (
                    term TEXT NOT NULL,
                    number INTEGER NOT NULL REFERENCES juz_amma_surahs(number),
                    PRIMARY KEY (term, number)
                );
                INSERT INTO juz_amma_surahs VALUES
                    (78, 'An-Naba', 'النبإ', 'an-naba', 'surahs/078-an-naba.mp3', 100);
                INSERT INTO juz_amma_search_terms VALUES ('naba', 78);
                """)

    def test_prepares_only_additional_surahs_and_indexes_manifest_aliases(self) -> None:
        recordings = prepare(self.audio, self.manifest)
        self.assertEqual([item.surah.number for item in recordings], list(range(1, 78)))
        self.assertEqual(recordings[0].surah.object_key, "surahs/001-al-fatihah.mp3")
        self.assertEqual(recordings[-1].surah.object_key, "surahs/077-al-mursalat.mp3")
        self.assertIn("aal e imran", recordings[2].terms)
        self.assertIn("الفاتحة", recordings[0].terms)

    def test_rejects_duplicate_chapter(self) -> None:
        self.manifest.write_text(json.dumps(self.entries + self.entries[:1]), encoding="utf-8")
        with self.assertRaisesRegex(ImportFailed, "Duplicate surah number"):
            manifest_names(self.manifest)

    def test_rejects_mismatched_url(self) -> None:
        self.entries[0]["url"] = self.entries[1]["url"]
        self.manifest.write_text(json.dumps(self.entries), encoding="utf-8")
        with self.assertRaisesRegex(ImportFailed, "mismatched audio URL for Surah 1"):
            manifest_names(self.manifest)

    def test_multipart_upload_completes_conditionally(self) -> None:
        recording = prepare(self.audio, self.manifest)[0]
        client = Mock()
        client.head_object.side_effect = [
            ClientError({"Error": {"Code": "404"}}, "HeadObject"),
            {
                "ContentLength": recording.surah.size_bytes,
                "ContentType": "audio/mpeg",
                "Metadata": {"sha256": recording.sha256, "surah-number": "1", "surah-name": "Al-Fatihah"},
            },
        ]
        client.create_multipart_upload.return_value = {"UploadId": "upload-id"}
        client.upload_part.side_effect = [{"ETag": "first"}, {"ETag": "second"}]
        with patch("scripts.import_surahs.MULTIPART_PART_BYTES", 8):
            self.assertEqual(upload(client, "test-bucket", recording), "uploaded and verified")
        client.complete_multipart_upload.assert_called_once_with(
            Bucket="test-bucket",
            Key=recording.surah.object_key,
            UploadId="upload-id",
            MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": "first"}, {"PartNumber": 2, "ETag": "second"}]},
            IfNoneMatch="*",
        )
        client.abort_multipart_upload.assert_not_called()

    def test_multipart_upload_aborts_if_the_recording_changes(self) -> None:
        recording = prepare(self.audio, self.manifest)[0]
        client = Mock()
        client.create_multipart_upload.return_value = {"UploadId": "upload-id"}
        client.upload_part.return_value = {"ETag": "part"}
        recording.path.write_bytes(b"edited recording")
        with patch("scripts.import_surahs.MULTIPART_PART_BYTES", 8):
            with self.assertRaisesRegex(ImportFailed, "Recording changed during import"):
                put_recording(client, "test-bucket", recording, {})
        client.abort_multipart_upload.assert_called_once_with(
            Bucket="test-bucket", Key=recording.surah.object_key, UploadId="upload-id"
        )
        client.complete_multipart_upload.assert_not_called()

    def test_catalog_backfill_is_repeatable_and_preserves_legacy_rows_and_terms(self) -> None:
        self.create_legacy_catalog()
        recordings = prepare(self.audio, self.manifest)
        write_catalog(self.database, recordings)
        write_catalog(self.database, recordings[:1])

        engine = catalog_engine(self.database)
        self.addCleanup(engine.dispose)
        catalog = SQLAlchemySurahCatalog(engine)
        self.assertEqual([surah.number for surah in catalog.list()], list(range(1, 79)))
        self.assertEqual(catalog.get(1), recordings[0].surah)
        self.assertEqual([surah.number for surah in catalog.list("naba")], [78])
        self.assertEqual([surah.number for surah in catalog.list("aal e")], [3])
        with engine.connect() as connection:
            legacy_count = connection.exec_driver_sql("SELECT count(*) FROM juz_amma_surahs").scalar_one()
            legacy_term = connection.exec_driver_sql("SELECT term FROM juz_amma_search_terms").scalar_one()
        self.assertEqual(legacy_count, 1)
        self.assertEqual(legacy_term, "naba")

    def test_failed_catalog_write_rolls_back_initialization(self) -> None:
        self.create_legacy_catalog()
        recording = prepare(self.audio, self.manifest)[0]
        conflict = replace(recording, surah=replace(recording.surah, object_key="surahs/078-an-naba.mp3"))
        with self.assertRaises(IntegrityError):
            write_catalog(self.database, [conflict])
        with closing(sqlite3.connect(self.database.uri)) as connection:
            tables = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
        self.assertEqual(set(tables), {("juz_amma_surahs",), ("juz_amma_search_terms",)})
