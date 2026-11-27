"""scope load."""

from .service import (
    feature_evidence,
    fit_features,
    issue_makeup_orders,
    joint_completions,
    plan_makeup_orders,
    transform_windows,
)

complete_missing_from_zone = joint_completions

__all__ = (
    'fit_features', 'transform_windows', 'feature_evidence',
    'issue_makeup_orders', 'plan_makeup_orders', 'joint_completions',
    'complete_missing_from_zone',
)


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from .._compat_finder import resolve_symbol
    return resolve_symbol(name, __name__)
