# atlas-richie-storage-fileshare

Construct `FileShareStorage(transport, root="/")` with a dedicated export root.
Use `FtpTransport` for FTP/explicit FTPS, `SftpTransport` for OpenSSH SFTP
and `SmbTransport` for SMB. The latter two require the `sftp` or `smb`
extra. FTP defaults to certificate-verified TLS, SFTP checks the supplied
known-hosts file, and SMB requests encryption by default. Restrict the service
account to its export. Pass absolute paths in the server's own namespace.

Files are interoperable raw bytes. Uploads publish from a sibling temporary
file by rename. The server must support replacing an existing file by rename
(OpenSSH posix-rename for SFTP). Downloads return a seekable spool. Object
stat derives content type from the filename. File-share permissions apply,
custom metadata and per-object public ACLs are unsupported, and URL signing
returns the storage-core fallback result.
