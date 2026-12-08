"""Optional YAML decoder using PyYAML's safe constructors."""

from typing import Any

from . import DefinitionError, _unique_mapping

try:
    import yaml
except ModuleNotFoundError as error:
    raise ImportError(
        "install atlas-richie-statemachine-config[yaml] to load YAML"
    ) from error


class _DefinitionLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        return _unique_mapping(self.construct_pairs(node, deep=deep))


def load_yaml(source: str) -> Any:
    loader = _DefinitionLoader(source)
    try:
        return loader.get_single_data()
    except yaml.YAMLError as error:
        raise DefinitionError(
            "could not parse YAML state machine definition"
        ) from error
    finally:
        loader.dispose()
