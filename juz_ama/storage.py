from __future__ import annotations

from typing import TYPE_CHECKING

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from juz_ama.application import BackendUnavailable, SurahNotFound
from juz_ama.config import R2Config
from juz_ama.domain import Audio, ByteRange

if TYPE_CHECKING:
    from types_boto3_s3.client import S3Client
    from types_boto3_s3.type_defs import GetObjectRequestTypeDef


def r2_client(config: R2Config) -> S3Client:
    return boto3.client(
        "s3",
        endpoint_url=config.endpoint,
        aws_access_key_id=config.access_key_id,
        aws_secret_access_key=config.secret_access_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


class R2AudioStore:
    def __init__(self, client: S3Client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def open(self, key: str, byte_range: ByteRange | None) -> Audio:
        options: GetObjectRequestTypeDef = {"Bucket": self._bucket, "Key": key}
        if byte_range is not None:
            options["Range"] = f"bytes={byte_range.start}-{byte_range.end}"
        try:
            response = self._client.get_object(**options)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"NoSuchKey", "NotFound", "404"}:
                raise SurahNotFound from error
            raise BackendUnavailable("Audio storage unavailable") from error
        except BotoCoreError as error:
            raise BackendUnavailable("Audio storage unavailable") from error

        body = response["Body"]
        return Audio(
            chunks=body.iter_chunks(128 * 1024),
            close=body.close,
            size_bytes=response["ContentLength"],
            content_range=response.get("ContentRange"),
        )
