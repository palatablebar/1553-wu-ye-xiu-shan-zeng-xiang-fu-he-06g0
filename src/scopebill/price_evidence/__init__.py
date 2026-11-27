"""price evidence."""

from .service import (
    MakeupLedger,
    check_makeup_flow,
    close_batch,
    reconciliation_evidence,
    register_makeup_evidence,
    sign_makeup_plan,
)

__all__ = (
    'close_batch', 'reconciliation_evidence', 'MakeupLedger',
    'register_makeup_evidence', 'sign_makeup_plan', 'check_makeup_flow',
)


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from .._compat_finder import resolve_symbol
    return resolve_symbol(name, __name__)
