"""Discover Alembic component version directories in stable order."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ChangeLogRegistry:
    version_locations: tuple[Path, ...]

    def __post_init__(self) -> None:
        locations = tuple(
            dict.fromkeys(Path(path).resolve() for path in self.version_locations)
        )
        if not locations or any(not path.is_dir() for path in locations):
            raise ValueError("provide existing component version directories")
        object.__setattr__(self, "version_locations", locations)

    @classmethod
    def discover(cls, root: Path, patterns: Sequence[str]) -> "ChangeLogRegistry":
        """Expand each relative glob in order and deduplicate overlapping matches."""
        if isinstance(patterns, str):
            raise TypeError("provide a sequence of directory patterns")
        locations = []
        for pattern in patterns:
            matches = sorted(path for path in root.glob(pattern) if path.is_dir())
            if not matches:
                raise ValueError(f"no version directories match {pattern!r}")
            locations.extend(matches)
        return cls(tuple(locations))
