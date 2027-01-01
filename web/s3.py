"""S3 storage with prefixed store instances."""

import gzip
import logging
import mimetypes
from pathlib import PurePosixPath
from typing import BinaryIO, Optional

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from . import config

logger = logging.getLogger(__name__)


def _sanitize_for_log(value: str) -> str:
    return value.replace("\r", "").replace("\n", "")


def make_client():
    return boto3.client(
        "s3",
        endpoint_url=config.S3_ENDPOINT,
        aws_access_key_id=config.S3_ACCESS_KEY,
        aws_secret_access_key=config.S3_SECRET_KEY,
        region_name=config.S3_REGION,
        config=BotoConfig(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
            # Why: le bucket dans l'hôte laisse la CSP des TDB autoriser ce seul bucket (web/csp.py).
            s3={"addressing_style": "virtual"},
        ),
    )


_client = make_client()
logger.info("S3 storage: bucket=%s, endpoint=%s", config.S3_BUCKET, config.S3_ENDPOINT)


class S3Store:
    """S3 operations scoped to a key prefix."""

    def __init__(self, prefix: str):
        self.prefix = prefix

    def key(self, path: str) -> str:
        return f"{self.prefix}{path.replace(chr(92), '/').lstrip('/')}"

    def upload(self, path: str, content: bytes, content_type: Optional[str] = None) -> bool:
        k = self.key(path)
        if content_type is None:
            content_type, _ = mimetypes.guess_type(k)
            content_type = content_type or "application/octet-stream"
        try:
            _client.put_object(Bucket=config.S3_BUCKET, Key=k, Body=content, ContentType=content_type)
            return True
        except ClientError as e:
            logger.error("S3 upload failed for %s: %s", k, e)
            return False

    def upload_fileobj(self, path: str, fileobj: BinaryIO, content_type: Optional[str] = None) -> bool:
        return self.upload(path, fileobj.read(), content_type)

    def download(self, path: str) -> Optional[bytes]:
        k = self.key(path)
        try:
            response = _client.get_object(Bucket=config.S3_BUCKET, Key=k)
            return response["Body"].read()
        except ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                logger.debug("S3 file not found: %s", k)
                return None
            logger.error("S3 download failed for %s: %s", k, e)
            return None
        except BotoCoreError as e:
            logger.error("S3 unreachable while downloading %s: %s", k, e)
            return None

    def get_url(self, path: str, expires_in: int = 3600) -> Optional[str]:
        k = self.key(path)
        try:
            return _client.generate_presigned_url(
                "get_object",
                Params={"Bucket": config.S3_BUCKET, "Key": k},
                ExpiresIn=expires_in,
            )
        except ClientError as e:
            logger.error("Failed to generate presigned URL for %s: %s", k, e)
            return None

    def stream(self, path: str, chunk_size: int = 65_536):
        k = self.key(path)
        try:
            response = _client.get_object(Bucket=config.S3_BUCKET, Key=k)
            body = response["Body"]

            def chunks():
                try:
                    while True:
                        chunk = body.read(chunk_size)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    body.close()

            return chunks()
        except ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                logger.debug("S3 file not found: %s", k)
                return None
            logger.error("S3 stream failed for %s: %s", k, e)
            return None

    def head(self, path: str) -> Optional[dict]:
        """Object metadata as {"exists": True, "size", "etag"}; {"exists": False} on 404; None when S3 is unreachable."""
        k = self.key(path)
        try:
            response = _client.head_object(Bucket=config.S3_BUCKET, Key=k)
            return {"exists": True, "size": response["ContentLength"], "etag": response["ETag"].strip('"')}
        except ClientError as e:
            if e.response["Error"]["Code"] == "404":
                return {"exists": False}
            logger.error("S3 head failed for %s: %s", k, e)
            return None
        except BotoCoreError as e:
            logger.warning("S3 head unreachable for %s: %s", k, e)
            return None

    def exists(self, path: str) -> bool:
        k = self.key(path)
        try:
            _client.head_object(Bucket=config.S3_BUCKET, Key=k)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "404":
                return False
            logger.error("S3 head_object failed for %s: %s", k, e)
            return False

    def delete(self, path: str) -> bool:
        k = self.key(path)
        try:
            _client.delete_object(Bucket=config.S3_BUCKET, Key=k)
            logger.debug("Deleted from S3: %s", k)
            return True
        except ClientError as e:
            logger.error("S3 delete failed for %s: %s", k, e)
            return False

    def list_files(self, prefix: str = "", raise_errors: bool = False) -> list[dict]:
        """Files under prefix; raise_errors tells an unreachable S3 apart from an empty prefix."""
        full_prefix = self.key(prefix)
        files = []
        try:
            paginator = _client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=config.S3_BUCKET, Prefix=full_prefix):
                for obj in page.get("Contents", []):
                    files.append({
                        "path": obj["Key"][len(self.prefix) :],
                        "size": obj["Size"],
                        "last_modified": obj["LastModified"],
                        "etag": obj["ETag"].strip('"'),
                    })
        except (ClientError, BotoCoreError) as e:
            if raise_errors:
                raise
            logger.error("S3 list failed for prefix %s: %s", full_prefix, e)
        return files

    def list_directories(self, prefix: str = "") -> list[str]:
        if not config.S3_BUCKET:
            return []
        full_prefix = self.key(prefix)
        directories = set()
        try:
            response = _client.list_objects_v2(
                Bucket=config.S3_BUCKET,
                Prefix=full_prefix,
                Delimiter="/",
            )
            for common_prefix in response.get("CommonPrefixes", []):
                dir_path = common_prefix["Prefix"][len(full_prefix) :].rstrip("/")
                directories.add(dir_path)
        except (ClientError, BotoCoreError) as e:
            logger.error("S3 list directories failed for prefix %s: %s", full_prefix, e)
        return sorted(directories)


interactive = S3Store("interactive/")
sessions = S3Store("sessions/")
# Why: hors de `interactive/`, que l'application sert à tout utilisateur connecté et recopie sur le disque au démarrage.
uploads = S3Store("uploads/")
publications = S3Store("publications/")
job_inputs = S3Store("job-inputs/")
zendesk = S3Store("zendesk/")
models = S3Store("models/")


def list_prefix(bucket: str, prefix: str) -> list[str]:
    """All object keys under prefix in the given bucket. Callers must constrain bucket/prefix to trusted, validated inputs — no user-controlled values reach here."""
    keys: list[str] = []
    paginator = _client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            keys.append(obj["Key"])
    return keys


def etags_under(bucket: str, prefix: str) -> dict[str, str]:
    """{chemin relatif au préfixe: ETag} des objets sous prefix. ETag préservé par copy_object (sans gzip)."""
    # Why: l'ETag est comparable entre interactive/{slug}/ et son snapshot figé (même bucket, pas de
    # gzip). S3 injoignable renvoie {} comme list_files : deux {} égaux = pas de faux retard.
    etags: dict[str, str] = {}
    try:
        paginator = _client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                etags[obj["Key"][len(prefix) :]] = obj["ETag"].strip('"')
    except (ClientError, BotoCoreError) as e:
        logger.error("S3 etags failed for %s/%s: %s", _sanitize_for_log(bucket), _sanitize_for_log(prefix), e)
    return etags


def put_object(bucket: str, key: str, content: bytes, content_type: str) -> bool:
    """Dépose un objet dans un bucket donné, hors du préfixe d'un S3Store (bucket public, par exemple)."""
    try:
        _client.put_object(Bucket=bucket, Key=key, Body=content, ContentType=content_type)
        return True
    except (ClientError, BotoCoreError) as e:
        logger.error("S3 put failed for %s/%s: %s", bucket, key, e)
        return False


COMPRESSIBLE_EXTS = frozenset({".css", ".csv", ".html", ".js", ".json", ".map", ".mjs", ".svg", ".txt", ".xml"})


def _copy_gzipped(src_key: str, dst_bucket: str, dst_key: str) -> bool:
    """Copy src_key gzipped; False when the source is already encoded, compression does not pay, or S3 fails."""
    try:
        obj = _client.get_object(Bucket=config.S3_BUCKET, Key=src_key)
        if obj.get("ContentEncoding"):
            return False
        body = obj["Body"].read()
        packed = gzip.compress(body, mtime=0)
        if len(packed) >= len(body):
            return False
        _client.put_object(
            Bucket=dst_bucket,
            Key=dst_key,
            Body=packed,
            ContentType=obj.get("ContentType") or mimetypes.guess_type(dst_key)[0] or "application/octet-stream",
            ContentEncoding="gzip",
        )
        return True
    except ClientError as exc:
        logger.debug("gzip copy failed for %s, falling back to plain copy: %s", src_key, exc)
        return False


def copy_prefix(src_prefix: str, dst_bucket: str, dst_prefix: str) -> int:
    """Copy every object under src_prefix (in S3_BUCKET) to dst_bucket/dst_prefix. Returns count."""
    return _copy_keys(list_prefix(config.S3_BUCKET, src_prefix), src_prefix, dst_bucket, dst_prefix)


def delete_prefix(bucket: str, prefix: str) -> int:
    """Delete every object under prefix in the given bucket. Returns count."""
    keys = list_prefix(bucket, prefix)
    for key in keys:
        _client.delete_object(Bucket=bucket, Key=key)
    return len(keys)


def sync_prefix(src_prefix: str, dst_bucket: str, dst_prefix: str) -> int:
    """Copy src_prefix onto dst_bucket/dst_prefix, then prune destination orphans (copy before delete)."""
    src_keys = list_prefix(config.S3_BUCKET, src_prefix)
    copied = _copy_keys(src_keys, src_prefix, dst_bucket, dst_prefix, compress=True)
    src_rel = {key[len(src_prefix) :] for key in src_keys}
    for dst_key in list_prefix(dst_bucket, dst_prefix):
        if dst_key[len(dst_prefix) :] not in src_rel:
            _client.delete_object(Bucket=dst_bucket, Key=dst_key)
    return copied


def _copy_keys(src_keys: list[str], src_prefix: str, dst_bucket: str, dst_prefix: str, compress: bool = False) -> int:
    count = 0
    for src_key in src_keys:
        dst_key = f"{dst_prefix}{src_key[len(src_prefix) :]}"
        if (
            compress
            and PurePosixPath(src_key).suffix.lower() in COMPRESSIBLE_EXTS
            and _copy_gzipped(src_key, dst_bucket, dst_key)
        ):
            count += 1
            continue
        try:
            _client.copy_object(
                Bucket=dst_bucket,
                Key=dst_key,
                CopySource={"Bucket": config.S3_BUCKET, "Key": src_key},
            )
        except ClientError as exc:
            logger.debug("copy_object failed for %s, falling back to download/upload: %s", src_key, exc)
            body = _client.get_object(Bucket=config.S3_BUCKET, Key=src_key)["Body"].read()
            _client.put_object(Bucket=dst_bucket, Key=dst_key, Body=body)
        count += 1
    return count
