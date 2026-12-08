import io
import os
from uuid import uuid4

import pytest

from atlas_richie.storage_core import ObjectNotFoundError, StorageError
from atlas_richie.storage_fileshare import FileShareStorage
from atlas_richie.storage_fileshare.transports import (
    FtpTransport,
    SftpTransport,
    SmbTransport,
)


@pytest.mark.parametrize("protocol", ["ftp", "sftp", "smb"])
def test_lifecycle(protocol):
    prefix = "ATLAS_RICHIE_" + protocol.upper() + "_"
    host = os.getenv(prefix + "HOST")
    if not host:
        pytest.skip(prefix + "HOST is unset")
    user = os.environ[prefix + "USER"]
    password = os.getenv(prefix + "PASSWORD")
    common = dict(
        host=host,
        username=user,
        password=password,
        port=int(os.environ[prefix + "PORT"]),
    )
    if protocol == "ftp":
        transport = FtpTransport(
            **common, tls=os.getenv(prefix + "TLS", "true") == "true"
        )
    elif protocol == "sftp":
        transport = SftpTransport(
            **common,
            known_hosts=os.environ[prefix + "KNOWN_HOSTS"],
            private_key=os.getenv(prefix + "PRIVATE_KEY"),
        )
    else:
        transport = SmbTransport(
            **common,
            share=os.environ[prefix + "SHARE"],
            encrypt=os.getenv(prefix + "ENCRYPT", "true") == "true",
        )
    store = FileShareStorage(transport, root=os.getenv(prefix + "ROOT", "/"))
    bucket = os.environ[prefix + "BUCKET"]
    test_id = uuid4().hex
    first, second = test_id + "-a.txt", test_id + "-b.txt"
    try:
        assert store.put_object(bucket, first, io.BytesIO(b"first")).size == 5
        store.put_object(bucket, first, b"updated")
        store.put_object(bucket, second, b"more")
        with store.get_object(bucket, first).stream as stream:
            assert stream.read() == b"updated"
        assert store.stat_object(bucket, first).size == 7
        page = store.list_objects(bucket, prefix=test_id, limit=1)
        assert page.keys == (first,) and page.truncated
        assert store.list_objects(
            bucket, prefix=test_id, token=page.next_token
        ).keys == (second,)
        assert store.delete_object(bucket, first)
        assert not store.delete_object(bucket, first)
        with pytest.raises(ObjectNotFoundError):
            store.get_object(bucket, first)
        with pytest.raises(StorageError):
            store.put_object(bucket, "../file", b"")
        assert not store.presign_upload(bucket, first).success
    finally:
        store.delete_object(bucket, first)
        store.delete_object(bucket, second)
