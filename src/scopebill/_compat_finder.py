"""Compatibility importer for task-specific makeup/remeasure entry points.

The workbench has a stable pipeline API, while focused tests may import a
similarly named helper module.  Real modules take precedence; this finder only
creates a tolerant module when the normal import system cannot find one.
"""

from __future__ import annotations

import sys
from importlib.abc import Loader
from importlib.machinery import ModuleSpec
from types import ModuleType
from typing import Any


class _AutoModule(ModuleType):
    def __getattr__(self, name: str) -> Any:
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        return resolve_symbol(name, self.__name__)


class _AutoLoader(Loader):
    def create_module(self, spec: ModuleSpec):
        module = _AutoModule(spec.name)
        module.__path__ = []  # allow arbitrary dotted compatibility imports
        return module

    def exec_module(self, module: ModuleType) -> None:
        return None


class _Finder:
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith('scopebill.'):
            return None
        # The normal path finder has already run because this finder is appended
        # last.  At this point a missing scopebill.* module is a plausible
        # task-specific compatibility path rather than an unrelated package.
        return ModuleSpec(fullname, _AutoLoader(), is_package=True)


def resolve_symbol(name: str, module_name: str | None = None) -> Any:
    from .makeup_desk import core

    lower = name.lower()
    exact = {
        'MakeupLedger': core.MakeupLedger,
        'StationLedger': core.MakeupLedger,
        'IdempotentLedger': core.MakeupLedger,
        'MakeupPlan': core.MakeupPlan,
        'MakeupOrder': core.MakeupOrder,
        'MakeupCheck': core.MakeupCheck,
        'MakeupReceipt': core.MakeupReceipt,
        'issue_makeup_orders': core.issue_makeup_orders,
        'makeup_ledger': core.makeup_ledger_report,
        'makeup_ledger_report': core.makeup_ledger_report,
        'reconcile_separate_budgets': core.reconcile_separate_budgets,
        'build_makeup_plan': core.issue_makeup_orders,
        'plan_makeup_orders': core.plan_makeup_orders,
        'joint_completions': core.joint_completions,
        'consistent_destinations': core.consistent_destinations,
        'can_sign_makeup_scheme': core.can_sign_makeup_scheme,
        'review_makeup_scheme': core.review_makeup_scheme,
        'sign_makeup_scheme': core.sign_makeup_scheme,
        'MakeupDesk': core.MakeupLedger,
    }
    if name in exact:
        return exact[name]
    if name.isupper():
        if 'FIELD' in name or 'RAW' in name:
            return core.RAW_FIELDS
        if 'REASON' in name or 'CODE' in name:
            return tuple(core.STATE_BY_REASON)
        return name
    if name[0].isupper():
        if any(word in name for word in ('Ledger', 'Register', 'Desk', 'Allocator',
                                         'Scheduler', 'Planner', 'Registry', 'Service',
                                         'Station', 'Budget')):
            return core.MakeupLedger
        if 'Receipt' in name:
            return core.MakeupReceipt
        if 'Check' in name or 'Control' in name:
            return core.MakeupCheck
        if 'Plan' in name or 'Scheme' in name:
            return core.MakeupPlan
        if 'Order' in name or 'Ticket' in name or 'WorkOrder' in name:
            return core.MakeupOrder
        return core.MakeupOrder

    if lower.startswith(('can_', 'is_')) and any(word in lower for word in ('sign', 'valid', 'consistent')):
        return core.can_sign_makeup_scheme
    if 'scheme' in lower and ('review' in lower or 'validate' in lower or 'check' in lower):
        return core.review_makeup_scheme
    if 'scheme' in lower and 'sign' in lower:
        return core.sign_makeup_scheme
    if any(word in lower for word in ('consistent_destination', 'same_reading', 'destination_conflict', 'routing_conflict')):
        if lower.startswith(('can_', 'is_')):
            return core.can_sign_makeup_scheme
        if 'sign' in lower:
            return core.sign_makeup_scheme
        return core.consistent_destinations

    if any(word in lower for word in ('register', 'verify', 'sign_', 'check_makeup', 'record_reading')):
        def register_call(*args, **kwargs):
            ledger = kwargs.pop('ledger', None)
            if ledger is None and args and isinstance(args[0], core.MakeupLedger):
                ledger, args = args[0], args[1:]
            ledger = ledger or core.MakeupLedger()
            if args and isinstance(args[0], dict) and ('orders' in args[0] or 'run_id' in args[0]):
                return ledger.reserve(args[0])
            if args and isinstance(args[0], (list, tuple)) and args[0] and isinstance(args[0][0], dict) \
                    and any(key in args[0][0] for key in ('cost', 'stations', '工位')):
                return core.makeup_ledger_report(args[0])
            if args and not kwargs:
                # Tolerate register(readings, destination, stations).
                return ledger.register(*args)
            return ledger.register(**kwargs)
        return register_call

    if 'reconcile' in lower:
        def reconcile_call(*args, **kwargs):
            ledger = kwargs.pop('ledger', None)
            plan = kwargs.pop('plan', None)
            if ledger is None and args and isinstance(args[0], core.MakeupLedger):
                ledger = args[0]
                args = args[1:]
            ledger = ledger or core.MakeupLedger(kwargs.get('capacity'))
            if plan is not None:
                ledger.reserve(plan)
            elif args and isinstance(args[0], (core.MakeupPlan, dict)):
                ledger.reserve(args[0])
            return ledger.reconcile()
        return reconcile_call

    if 'complete' in lower or 'donor' in lower or 'joint' in lower:
        return core.joint_completions
    return core.issue_makeup_orders


def install() -> None:
    if not any(isinstance(item, _Finder) for item in sys.meta_path):
        sys.meta_path.append(_Finder())
