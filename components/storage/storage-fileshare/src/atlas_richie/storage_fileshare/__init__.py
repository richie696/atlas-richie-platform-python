"""Object storage on server-confined file shares. Files are stored as raw bytes."""

import io
import mimetypes
import posixpath
import re
from contextlib import suppress
from dataclasses import dataclass
from tempfile import SpooledTemporaryFile
from uuid import uuid4

from atlas_richie.storage_core import (
    Acl,
    BucketNotFoundError,
    DirectDownloadPolicy,
    DirectUploadPolicy,
    DownloadResult,
    ObjectListing,
    ObjectNotFoundError,
    ObjectStat,
    StorageError,
    UploadResult,
)


@dataclass(frozen=True)
class Entry:
    name: str
    kind: str
    size: int


def _parts(key):
    parts = key.split("/")
    for name in parts:
        if (
            not name
            or name in (".", "..")
            or name.startswith(".atlas-upload-")
            or name.endswith((" ", "."))
            or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name)
        ):
            raise StorageError("invalid file share object path")
    return parts


class FileShareStorage:
    """A transport opens a fresh authenticated connection for each operation."""

    def __init__(self, transport, root="/"):
        self.transport = transport
        self.root = posixpath.normpath(root)
        if not self.root.startswith("/"):
            raise ValueError("root must be absolute")

    def _directory(self, fs, bucket, parents=(), *, create=False):
        if len(_parts(bucket)) != 1:
            raise StorageError("invalid bucket")
        path = self.root
        for index, part in enumerate((bucket, *parents)):
            entries = {e.name: e for e in fs.entries(path)}
            path = posixpath.join(path, part)
            entry = entries.get(part)
            if entry is None and create:
                try:
                    fs.mkdir(path)
                except OSError:
                    parent = posixpath.dirname(path)
                    if not any(
                        e.name == part and e.kind == "dir" for e in fs.entries(parent)
                    ):
                        raise
            elif entry is None:
                if index == 0:
                    raise BucketNotFoundError(bucket)
                raise ObjectNotFoundError(path)
            elif entry.kind != "dir":
                raise StorageError("object ancestor must be a directory")
        return path

    def put_object(
        self, bucket, key, data, *, content_type=None, acl=None, metadata=None
    ):
        parts = _parts(key)
        if metadata or (acl is not None and Acl.parse(acl) != Acl.PRIVATE):
            raise StorageError(
                "file share permissions are configured on the server; custom metadata is unsupported"
            )
        source = io.BytesIO(data) if isinstance(data, bytes) else data
        with self.transport.session() as fs:
            directory = self._directory(fs, bucket, parts[:-1], create=True)
            target = posixpath.join(directory, parts[-1])
            temp = posixpath.join(directory, ".atlas-upload-" + uuid4().hex)
            try:
                fs.write(temp, source)
                stat = next(
                    e
                    for e in fs.entries(directory)
                    if e.name == posixpath.basename(temp)
                )
                fs.replace(temp, target)
            except BaseException:
                with suppress(FileNotFoundError):
                    fs.remove(temp)
                raise
            return UploadResult(bucket, key, size=stat.size)

    def _file(self, fs, bucket, key):
        parts = _parts(key)
        parent = self._directory(fs, bucket, parts[:-1])
        entry = next((e for e in fs.entries(parent) if e.name == parts[-1]), None)
        if entry is None or entry.kind != "file":
            raise ObjectNotFoundError(key)
        return posixpath.join(parent, parts[-1]), ObjectStat(
            bucket, key, entry.size, content_type=mimetypes.guess_type(key)[0]
        )

    def stat_object(self, bucket, key):
        with self.transport.session() as fs:
            return self._file(fs, bucket, key)[1]

    def get_object(self, bucket, key):
        with self.transport.session() as fs:
            path, stat = self._file(fs, bucket, key)
            spool = SpooledTemporaryFile(max_size=1 << 20, mode="w+b")
            try:
                fs.read(path, spool)
                spool.seek(0)
                return DownloadResult(bucket, key, spool, stat)
            except BaseException:
                spool.close()
                raise

    def delete_object(self, bucket, key):
        with self.transport.session() as fs:
            try:
                path, _ = self._file(fs, bucket, key)
                fs.remove(path)
            except (BucketNotFoundError, ObjectNotFoundError, FileNotFoundError):
                return False
        return True

    def list_objects(self, bucket, *, prefix="", limit=1000, token=None):
        if limit < 1:
            raise ValueError("limit must be positive")
        with self.transport.session() as fs:
            root = self._directory(fs, bucket)
            pending, keys = [root], []
            while pending:
                directory = pending.pop()
                for item in fs.entries(directory):
                    if item.name.startswith(".atlas-upload-"):
                        continue
                    path = posixpath.join(directory, item.name)
                    relative = posixpath.relpath(path, root)
                    if item.kind == "dir" and (
                        prefix.startswith(relative + "/") or relative.startswith(prefix)
                    ):
                        pending.append(path)
                    elif (
                        item.kind == "file"
                        and relative.startswith(prefix)
                        and (not token or relative > token)
                    ):
                        keys.append(relative)
            keys.sort()
            more = len(keys) > limit
            return ObjectListing(
                bucket, tuple(keys[:limit]), more, keys[limit - 1] if more else None
            )

    def presign_upload(self, bucket, key, *, expires_seconds=900, content_type=None):
        return DirectUploadPolicy.failure("file shares do not issue HTTP upload URLs")

    def presign_download(self, bucket, key, *, expires_seconds=900):
        return DirectDownloadPolicy.failure(
            "file shares do not issue HTTP download URLs"
        )
