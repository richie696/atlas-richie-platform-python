"""Request-local messages, cache-backed dictionaries and opt-in response enrichment."""

import json
import re
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import fields, is_dataclass
from pathlib import Path
from types import MappingProxyType


_locale = ContextVar("atlas_i18n_locale", default=None)


def _tag(value):
    parts = value.replace("_", "-").split("-")
    if not re.fullmatch(r"[A-Za-z]{2,8}", parts[0]) or any(not re.fullmatch(r"[A-Za-z0-9]{1,8}", s) for s in parts[1:]):
        raise ValueError("invalid locale")
    return "-".join([parts[0].lower(), *(p.upper() if len(p) == 2 else p.title() for p in parts[1:])])


@contextmanager
def use_locale(locale):
    token = _locale.set(_tag(locale))
    try:
        yield
    finally:
        _locale.reset(token)


class MessageCatalog:
    def __init__(self, bundles, default_locale="zh-CN"):
        self.default_locale = _tag(default_locale)
        self.bundles = {}
        for locale, messages in bundles.items():
            if not isinstance(messages, Mapping) or any(not isinstance(k, str) or not isinstance(v, str)
                                                         for k, v in messages.items()):
                raise ValueError("locale bundle must map string keys to strings")
            self.bundles[_tag(locale)] = MappingProxyType(dict(messages))
        self.bundles = MappingProxyType(self.bundles)

    @classmethod
    def from_directory(cls, directory, default_locale="zh-CN"):
        paths = sorted(Path(directory).glob("*.json"))
        if not paths:
            raise ValueError("no locale bundles found")
        return cls({p.stem: json.loads(p.read_text("utf-8")) for p in paths}, default_locale)

    def get(self, key, *args, locale=None):
        selected = _tag(locale) if locale else _locale.get() or self.default_locale
        message = key
        for tag in (selected, self.default_locale):
            while tag:
                if key in self.bundles.get(tag, {}):
                    message = self.bundles[tag][key]
                    break
                tag = tag.rpartition("-")[0]
            else:
                continue
            break
        if not args:
            return message
        values = iter(args)
        return re.sub(r"\\\\\{\}|\\\{\}|\{\}", lambda match: (
            "{}" if match[0] == r"\{}" else ("\\" if match[0].startswith("\\") else "") + str(next(values, "{}"))
        ), message)


class Dictionaries:
    """Inject the platform cache FieldOps and KeyOps from the same cache namespace."""

    def __init__(self, field_ops, key_ops):
        self._fields = field_ops
        self._keys = key_ops

    def add(self, key, translations):
        for locale, value in translations.items():
            self._fields.set("platform:i18n:" + key, locale, value)

    def add_many(self, dictionaries):
        for key, translations in dictionaries.items():
            self._fields.set_all("platform:i18n:" + key, translations, 7 * 86400 * 1000)

    def get_all(self, key):
        return self._fields.get_all("platform:i18n:" + key, str) or {}

    def get(self, key, locale):
        value = self._fields.get("platform:i18n:" + key, locale, str)
        return key if value is None else value

    def delete(self, key):
        self._keys.remove_cache("platform:i18n:" + key)

    def collect(self, data):
        """Collect only dataclass fields marked with metadata={"i18n": True}."""
        result, seen, pending = {}, set(), [data]
        while pending:
            item = pending.pop()
            if id(item) in seen:
                continue
            seen.add(id(item))
            if is_dataclass(item) and not isinstance(item, type):
                for f in fields(item):
                    value = getattr(item, f.name)
                    if f.metadata.get("i18n"):
                        if value is not None and not isinstance(value, str):
                            raise TypeError("a dictionary key must be a string")
                        if value and value.strip() and value not in result:
                            result[value] = self.get_all(value)
                    else:
                        pending.append(value)
            elif isinstance(item, Mapping):
                pending.extend(item.values())
            elif isinstance(item, (list, tuple, set, frozenset)):
                pending.extend(item)
        return result

    def enrich(self, response, *, enabled=True):
        if enabled and response.get("success") and response.get("data") is not None:
            return {**response, "i18nDict": self.collect(response["data"])}
        return response
