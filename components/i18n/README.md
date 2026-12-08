# atlas-richie-i18n

Load UTF-8 JSON files such as `en.json` and `zh-CN.json` using
`MessageCatalog.from_directory(path)`. A bundle maps message keys to templates
with positional `{}` placeholders. Use `with use_locale("en-US"):` at the
request boundary, or supply `locale=` explicitly. Lookup tries the requested
locale and its parents, then the configured default and its parents. A missing
translation returns its key.

Pass cache FieldOps and KeyOps to `Dictionaries` to maintain shared dictionaries.
Mark a dataclass field with `field(metadata={"i18n": True})`. Call
`enrich(response)` on an opted-in response to populate `i18nDict` from the
marked fields in its data or page records. Keys in unmarked fields are ignored.

Set `ATLAS_RICHIE_CACHE_REDIS_URL` to run the shared-dictionary integration
test with the platform Redis cache adapter. It verifies writes, updates, lookup
and deletion through two clients in an isolated key namespace.
