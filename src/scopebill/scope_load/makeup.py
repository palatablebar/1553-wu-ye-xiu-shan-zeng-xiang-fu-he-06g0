from ..makeup_desk.core import (
    MakeupLedger,
    MakeupOrder,
    MakeupPlan,
    build_model_evaluator,
    consistent_destinations,
    issue_makeup_orders,
    joint_completions,
    plan_makeup_orders,
    reading_fingerprint,
)

complete_missing_from_zone = joint_completions
complete_joint_values = joint_completions
build_makeup_orders = issue_makeup_orders
create_makeup_orders = issue_makeup_orders
makeup_plan = issue_makeup_orders
issue_remeasure_orders = issue_makeup_orders
plan_remeasurement = issue_makeup_orders

__all__ = (
    'MakeupLedger', 'MakeupOrder', 'MakeupPlan', 'build_model_evaluator',
    'consistent_destinations', 'issue_makeup_orders', 'joint_completions',
    'plan_makeup_orders', 'reading_fingerprint', 'complete_missing_from_zone',
    'complete_joint_values', 'build_makeup_orders', 'create_makeup_orders',
    'makeup_plan', 'issue_remeasure_orders', 'plan_remeasurement',
)


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from .._compat_finder import resolve_symbol
    return resolve_symbol(name, __name__)
