"""FTP, OpenSSH SFTP and SMB2/3 client sessions."""

import ftplib
import posixpath
import shutil
import ssl
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import Entry


@dataclass
class FtpTransport:
    host: str
    username: str
    password: str = field(repr=False)
    port: int = 21
    tls: bool = True
    timeout: float = 30

    @contextmanager
    def session(self):
        client = (
            ftplib.FTP_TLS(context=ssl.create_default_context())
            if self.tls
            else ftplib.FTP()
        )
        try:
            client.connect(self.host, self.port, timeout=self.timeout)
            client.login(self.username, self.password)
            if self.tls:
                client.prot_p()
            yield _Ftp(client)
        finally:
            client.close()


class _Ftp:
    def __init__(self, client):
        self.client = client

    def entries(self, path):
        for name, facts in self.client.mlsd(path):
            if facts.get("type") in ("file", "dir"):
                yield Entry(name, facts["type"], int(facts.get("size", 0)))

    def mkdir(self, path):
        try:
            self.client.mkd(path)
        except ftplib.error_perm as exc:
            raise OSError("FTP MKD failed") from exc

    def write(self, path, source):
        self.client.storbinary("STOR " + path, source)

    def read(self, path, dest):
        self.client.retrbinary("RETR " + path, dest.write)

    def replace(self, src, dst):
        self.client.rename(src, dst)

    def remove(self, path):
        try:
            self.client.delete(path)
        except ftplib.error_perm:
            if not any(
                e.name == posixpath.basename(path)
                for e in self.entries(posixpath.dirname(path))
            ):
                raise FileNotFoundError(path) from None
            raise


@dataclass
class SftpTransport:
    host: str
    username: str
    known_hosts: str
    private_key: str | None = None
    password: str | None = field(default=None, repr=False)
    port: int = 22
    timeout: float = 30

    @contextmanager
    def session(self):
        import paramiko

        with paramiko.SSHClient() as ssh:
            ssh.load_host_keys(self.known_hosts)
            ssh.connect(
                self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                key_filename=self.private_key,
                timeout=self.timeout,
                banner_timeout=self.timeout,
                auth_timeout=self.timeout,
                look_for_keys=False,
                allow_agent=False,
            )
            with ssh.open_sftp() as channel:
                channel.get_channel().settimeout(self.timeout)
                yield _Sftp(channel)


class _Sftp:
    def __init__(self, channel):
        self.channel = channel

    def entries(self, path):
        for e in self.channel.listdir_attr(path):
            if stat.S_ISDIR(e.st_mode) or stat.S_ISREG(e.st_mode):
                yield Entry(
                    e.filename, "dir" if stat.S_ISDIR(e.st_mode) else "file", e.st_size
                )

    def write(self, path, source):
        self.channel.putfo(source, path)

    def read(self, path, dest):
        self.channel.getfo(path, dest)

    def mkdir(self, path):
        self.channel.mkdir(path)

    def replace(self, src, dst):
        self.channel.posix_rename(src, dst)

    def remove(self, path):
        self.channel.remove(path)


@dataclass
class SmbTransport:
    host: str
    share: str
    username: str
    password: str = field(repr=False)
    port: int = 445
    encrypt: bool = True
    timeout: float = 30

    @contextmanager
    def session(self):
        import smbclient

        if any(c in self.share for c in "/\\") or self.share in ("", ".", ".."):
            raise ValueError("expected a single share name")
        cache = {}
        opts = {"connection_cache": cache, "port": self.port}
        try:
            smbclient.register_session(
                self.host,
                username=self.username,
                password=self.password,
                encrypt=self.encrypt,
                connection_timeout=self.timeout,
                **opts,
            )
            yield _Smb(smbclient, "//" + self.host + "/" + self.share, opts)
        finally:
            smbclient.reset_connection_cache(connection_cache=cache)


class _Smb:
    def __init__(self, api, root, options):
        self.api, self.root, self.options = api, root, options

    def _path(self, path):
        return (self.root + path).replace("/", "\\")

    def entries(self, path):
        for e in self.api.scandir(self._path(path), **self.options):
            if e.is_symlink():
                continue
            kind = "dir" if e.is_dir(follow_symlinks=False) else "file"
            yield Entry(e.name, kind, e.smb_info.end_of_file)

    def write(self, path, source):
        with self.api.open_file(self._path(path), mode="xb", **self.options) as f:
            shutil.copyfileobj(source, f)

    def read(self, path, dest):
        with self.api.open_file(self._path(path), mode="rb", **self.options) as f:
            shutil.copyfileobj(f, dest)

    def mkdir(self, path):
        self.api.mkdir(self._path(path), **self.options)

    def replace(self, src, dst):
        self.api.replace(self._path(src), self._path(dst), **self.options)

    def remove(self, path):
        self.api.remove(self._path(path), **self.options)
