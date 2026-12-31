"""Load isolated copies of the standalone XT script from one source revision."""

from functools import lru_cache
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

XT_SCRIPT = str(
    Path(__file__).resolve().parents[1]
    / "omero_imaris_connector"
    / "XTOmeroConnector.py"
)


@lru_cache(maxsize=4)
def _compiled_connector(name):
    """Inputs: fixture alias. Output: compiled code, never a module or mutable globals."""
    return SourceFileLoader(name, XT_SCRIPT).get_code(name)


class _ConnectorLoader(SourceFileLoader):
    """Avoid retaining a new copy of every code object for each test under coverage."""

    def get_code(self, fullname):
        """Inputs: fixture alias. Output: the code for this test process's checkout."""
        return _compiled_connector(fullname)


def load_xt_module(name):
    """Inputs: fixture alias. Output: a fresh, unregistered XT module."""
    loader = _ConnectorLoader(name, XT_SCRIPT)
    spec = spec_from_loader(name, loader)
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module
