from .makeup import *  # noqa: F401,F403
from .makeup import __all__  # noqa: F401


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from .._compat_finder import resolve_symbol
    return resolve_symbol(name, __name__)
