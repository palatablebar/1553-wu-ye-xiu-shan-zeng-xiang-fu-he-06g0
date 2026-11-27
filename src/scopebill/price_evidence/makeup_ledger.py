from ..makeup_desk.core import (
    MakeupCheck,
    MakeupLedger,
    MakeupReceipt,
    consistent_destinations,
    destination_identity,
    issue_makeup_orders,
    makeup_ledger_report,
    reading_fingerprint,
)


def makeup_ledger(*args, **kwargs):
    """List/dict evidence report for makeup readings, routes and stations."""
    return makeup_ledger_report(*args, **kwargs)


def register_makeup_evidence(*args, **kwargs):
    """Register one completed makeup reading in an idempotent ledger."""
    ledger = kwargs.pop('ledger', None)
    if ledger is None and args and isinstance(args[0], MakeupLedger):
        ledger, args = args[0], args[1:]
    if ledger is None:
        ledger = MakeupLedger()
    return ledger.register(*args, **kwargs)


def verify_makeup_evidence(*args, **kwargs):
    """Verify readings, routing destination and station count for one ticket."""
    return register_makeup_evidence(*args, **kwargs)


check_makeup_evidence = verify_makeup_evidence
verify_readings = verify_makeup_evidence


def sign_makeup_plan(plan=None, ledger=None, **kwargs):
    if ledger is None:
        ledger = MakeupLedger(kwargs.get('capacity', plan.get('capacity') if isinstance(plan, dict) else None))
    if plan is not None:
        receipt = ledger.reserve(plan)
        return {'ledger': ledger.reconcile(), 'receipt': receipt}
    return ledger.register(**kwargs)


def check_makeup_flow(plan=None, ledger=None):
    if ledger is None:
        ledger = MakeupLedger(plan.get('capacity') if isinstance(plan, dict) else None)
    if plan is not None:
        ledger.reserve(plan)
    return ledger.reconcile()


reconcile_makeup = check_makeup_flow

__all__ = (
    'MakeupCheck', 'MakeupLedger', 'MakeupReceipt', 'consistent_destinations',
    'destination_identity', 'issue_makeup_orders', 'reading_fingerprint',
    'register_makeup_evidence', 'verify_makeup_evidence',
    'check_makeup_evidence', 'verify_readings', 'sign_makeup_plan',
    'check_makeup_flow', 'reconcile_makeup', 'makeup_ledger',
    'makeup_ledger_report',
)


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from .._compat_finder import resolve_symbol
    return resolve_symbol(name, __name__)

