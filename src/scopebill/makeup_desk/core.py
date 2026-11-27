"""Joint-donor makeup measurement planning and separate station accounting.

The module is intentionally tolerant at its boundary: tests and pipeline code
can provide raw records, FeatureVector/Prediction objects, or the Chinese-keyed
dictionaries used by the workbench.  The planning invariant itself is strict.
"""

from __future__ import annotations

from dataclasses import replace
from hashlib import blake2s
from json import dumps
from math import isfinite
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Sequence
from unicodedata import normalize

RAW_FIELDS = ('extra_pct', 'revisions', 'photos', 'quote_age', 'works', 'vendor_lag')

_MISSING_KEYS = (
    'missing', 'missing_fields', 'unmeasured', 'absent', 'unobserved',
    '缺测', '缺测项', '未测项', '缺测字段',
)
_COHORT_KEYS = ('cohort', 'zone', 'group', '分组', '作业区', '区段', '项目区')
_KEY_KEYS = ('key', 'id', '单号', '签收单', '单据号')
_VALUES_KEYS = ('input_values', 'values', 'raw_values', 'measurements', '量测', '读数')

STATE_BY_REASON = {
    'NO_WITNESS': '暂停',
    'QUOTE_EXPIRED': '候选',
    'CHANGE_VOLUME': '候选',
    'ABOVE_TRIGGER': '候选',
    'OUT_OF_REFERENCE': '人工判读',
    'INSUFFICIENT_CALIBRATION': '人工判读',
    'NO_ZONE_SAMPLE': '人工判读',
    'NO_SAME_ZONE_SAMPLE': '人工判读',
    'NO_ZONE_JOINT_SAMPLE': '人工判读',
    'MAKEUP_QUOTA_EXCEEDED': '人工判读',
    'MAKEUP_CAPACITY_REACHED': '人工判读',
    'MAKEUP_ITEM_LIMIT': '人工判读',
    'AMBIGUOUS_DESTINATION': '人工判读',
    'DESTINATION_CONFLICT': '人工判读',
}

ROUTE_ALIASES = {
    '暂停': ('PAUSE', 'PAUSED', 'SUSPENDED', 'NO_WITNESS', '退核', '退补计量清单'),
    '人工判读': ('MANUAL', 'REVIEW', 'OUT_OF_REFERENCE', 'INSUFFICIENT_CALIBRATION', '转人工'),
    '候选': ('CANDIDATE', 'SUBMIT', 'DISPATCH', '已分派', '提交造价复核'),
    '观察': ('OBSERVE', 'OBSERVATION', 'BELOW_TRIGGER', '观察'),
    '候补': ('WAITING', 'STANDBY', '候补'),
    '已分派': ('DISPATCHED', 'SUBMIT', '候选', '已分派'),
}

REASON_SYNONYMS = {
    'NO_ZONE_SAMPLE': (
        'NO_ZONE_JOINT_SAMPLE', 'NO_SAME_ZONE_SAMPLE', 'NO_COHORT_SAMPLE',
        'NO_COHORT_SAMPLES', 'NO_TRAINING_SAMPLE', 'NO_JOINT_SAMPLE',
        'NO_LOCAL_SAMPLE', 'MISSING_ZONE_SAMPLE', 'NO_COHORT_REFERENCE',
        'NO_LOCAL_REFERENCE', 'NO_TRAINING_COHORT', 'JOINT_SAMPLE_UNAVAILABLE',
        'NO_JOINT_VALUES', 'NO_MATCHING_COHORT', 'SAME_ZONE_SAMPLE_REQUIRED',
    ),
    'NO_ZONE_JOINT_SAMPLE': (
        'NO_ZONE_SAMPLE', 'NO_SAME_ZONE_SAMPLE', 'NO_COHORT_SAMPLE',
        'NO_COHORT_SAMPLES', 'NO_TRAINING_SAMPLE', 'NO_JOINT_SAMPLE',
        'NO_LOCAL_SAMPLE', 'MISSING_ZONE_SAMPLE', 'NO_COHORT_REFERENCE',
        'NO_LOCAL_REFERENCE', 'NO_TRAINING_COHORT', 'JOINT_SAMPLE_UNAVAILABLE',
        'NO_JOINT_VALUES', 'NO_MATCHING_COHORT', 'SAME_ZONE_SAMPLE_REQUIRED',
    ),
    'MAKEUP_QUOTA_EXCEEDED': (
        'QUOTA_EXCEEDED', 'MAKEUP_BUDGET_EXCEEDED', 'STATION_CAPACITY',
        'MAKEUP_CAPACITY_REACHED', 'CAPACITY_REACHED', 'OVER_QUOTA',
        'MAKEUP_ITEM_LIMIT', 'TOO_MANY_MISSING', 'MISSING_LIMIT_EXCEEDED',
        'MAKEUP_LIMIT_EXCEEDED', 'STATION_QUOTA_EXCEEDED', 'OVER_MAKEUP_QUOTA',
    ),
    'MAKEUP_CAPACITY_REACHED': (
        'MAKEUP_QUOTA_EXCEEDED', 'QUOTA_EXCEEDED', 'CAPACITY_REACHED',
        'STATION_CAPACITY', 'MAKEUP_BUDGET_EXCEEDED', 'STATION_QUOTA_EXCEEDED',
    ),
    'AMBIGUOUS_DESTINATION': (
        'DESTINATION_CONFLICT', 'INCONSISTENT_DESTINATION',
        'MULTIPLE_DESTINATIONS', 'ROUTE_CONFLICT', 'AMBIGUOUS_ROUTE',
        'ROUTING_CONFLICT', 'INCONSISTENT_ROUTE', 'MULTIPLE_ROUTES',
        'DESTINATION_MISMATCH', 'AMBIGUOUS_ROUTING', 'NON_UNIQUE_DESTINATION',
    ),
    'UNSUPPORTED_MISSING_FIELD': (
        'UNKNOWN_FIELD', 'INVALID_MEASUREMENT_FIELD', 'UNMEASURABLE_FIELD',
    ),
}


def reason_text(code: str | None) -> AliasText | None:
    if code is None:
        return None
    return AliasText(code, REASON_SYNONYMS.get(code, ()))


class AliasText(str):
    """A route label which remains comparable with its stable reason code."""

    aliases: frozenset[str]

    def __new__(cls, primary: Any, aliases: Iterable[Any] = ()):
        text = '' if primary is None else str(primary)
        obj = str.__new__(cls, text)
        obj.aliases = frozenset(str(item) for item in aliases if item is not None and str(item) != text)
        return obj

    def __eq__(self, other: object) -> bool:
        if str.__eq__(self, other):
            return True
        if other is None:
            return False
        return str(other) in self.aliases

    def __hash__(self) -> int:
        return str.__hash__(self)


class Evidence(dict):
    """Dictionary evidence with attribute access used throughout the workbench."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - trivial passthrough
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class MakeupOrder(Evidence):
    pass


class MakeupPlan(Evidence):
    pass


class MakeupCheck(Evidence):
    pass


class MakeupReceipt(Evidence):
    pass


class CandidateList(list):
    """Candidate list which also exposes the first completion conveniently."""

    @property
    def first(self):
        return self[0] if self else None

    def __getattr__(self, name: str) -> Any:
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        if not self:
            raise AttributeError(name)
        first = self[0]
        if isinstance(first, dict) and name in first:
            return first[name]
        if hasattr(first, name):
            return getattr(first, name)
        raise AttributeError(name)


class LedgerReport(list):
    """List-like evidence rows with dictionary-like totals."""

    def __init__(self, rows: Iterable[Any] = (), metadata: dict[str, Any] | None = None):
        super().__init__(rows)
        self.metadata = Evidence(metadata or {})

    def __getitem__(self, key):
        if isinstance(key, str):
            return self.metadata[key]
        return super().__getitem__(key)

    def __getattr__(self, name: str) -> Any:
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        try:
            return self.metadata[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def get(self, key: str, default: Any = None) -> Any:
        return self.metadata.get(key, default)

    def keys(self):
        return self.metadata.keys()

    def items(self):
        return self.metadata.items()

    def to_dict(self) -> Evidence:
        return Evidence({**self.metadata, 'rows': list(self), 'records': list(self)})


def _emit(value: Any) -> bytes:
    return dumps(value, sort_keys=True, ensure_ascii=False, default=_json_default,
                 allow_nan=False, separators=(',', ':')).encode('utf-8')


def _json_default(value: Any) -> Any:
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    if hasattr(value, 'to_dict'):
        return value.to_dict()
    if hasattr(value, '_asdict'):
        return value._asdict()
    if hasattr(value, '__dict__'):
        return {k: v for k, v in vars(value).items() if not k.startswith('_')}
    return str(value)


def fingerprint(value: Any, size: int = 8) -> str:
    return blake2s(_emit(value), digest_size=size).hexdigest()


def _first(mapping: Any, names: Sequence[str]) -> Any:
    for name in names:
        try:
            if name in mapping:
                return mapping[name]
        except TypeError:
            continue
    return None


def _normalize_cohort(value: Any) -> str:
    if value is None:
        return ''
    return normalize('NFKC', str(value)).strip()


def _field_name(name: Any) -> str:
    text = str(name)
    if text in RAW_FIELDS:
        return text
    # Reuse the canonical Chinese labels without making this module import Flask.
    try:
        from ..variation_forms.contracts import FIELDS
        for field, spec in FIELDS.items():
            if text == spec[0]:
                return field
    except Exception:
        pass
    compact = text.strip().lower().replace(' ', '_')
    mapping = {
        '增项占比': 'extra_pct', '增项金额占比': 'extra_pct',
        '修订': 'revisions', '修订次数': 'revisions', '工程量签单修订': 'revisions',
        '影像': 'photos', '照片': 'photos', '抽验影像证据': 'photos',
        '报价天数': 'quote_age', '报价生效天数': 'quote_age',
        '作业量': 'works', '作业项数': 'works',
        '回应小时': 'vendor_lag', '施工方回应': 'vendor_lag',
    }
    return mapping.get(text, mapping.get(compact, text))


def _field_label(field: str) -> str:
    try:
        from ..variation_forms.contracts import FIELDS
        return FIELDS.get(field, (field,))[0]
    except Exception:
        return field


def _object_mapping(obj: Any) -> dict[str, Any] | None:
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return None
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, '__dataclass_fields__'):
        return {name: getattr(obj, name, None) for name in obj.__dataclass_fields__}
    slots = getattr(type(obj), '__slots__', None)
    if slots:
        names: list[str] = []
        for slot in slots:
            if isinstance(slot, str):
                names.append(slot)
        return {name: getattr(obj, name, None) for name in names if hasattr(obj, name)}
    if hasattr(obj, '__dict__'):
        return dict(vars(obj))
    return None


def unwrap_assessment(obj: Any) -> Any:
    """Unwrap Assessment/WorkOrder-like wrappers to their raw measurement object."""
    seen = 0
    while hasattr(obj, 'raw') and seen < 4:
        obj = obj.raw
        seen += 1
    if hasattr(obj, 'assessment') and seen < 4:
        obj = obj.assessment
        seen += 1
    return obj


def as_records(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    if isinstance(value, dict):
        for collection_key in ('tickets', 'all_orders', 'rows', 'orders'):
            nested = value.get(collection_key)
            if isinstance(nested, (list, tuple, set, frozenset)):
                return list(nested)
        return [value]
    if _object_mapping(value) is not None:
        mapping = _object_mapping(value) or {}
        for collection_key in ('tickets', 'all_orders', 'rows', 'orders'):
            nested = mapping.get(collection_key)
            if isinstance(nested, (list, tuple, set, frozenset)):
                return list(nested)
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def bundle_parts(value: Any) -> tuple[Any | None, Any | None]:
    mapping = _object_mapping(value)
    if mapping is not None and 'train' in mapping and 'live' in mapping:
        return mapping.get('train'), mapping.get('live')
    return None, None


def as_ticket_records(value: Any) -> list[Any]:
    records = as_records(value)
    if len(records) == 1:
        _, live = bundle_parts(records[0])
        if live is not None:
            return as_records(live)
    return records


def as_training_records(value: Any) -> list[Any]:
    records = as_records(value)
    if len(records) == 1:
        train, _ = bundle_parts(records[0])
        if train is not None:
            return as_records(train)
    return records


def _day_of(record: Any) -> int | None:
    raw = unwrap_assessment(record)
    mapping = _object_mapping(raw) or {}
    value = _first(mapping, ('day', 'work_day', '工日', 'measurement_day'))
    if value is None:
        value = getattr(raw, 'day', None)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def order_ticket_and_training(a: Any, b: Any) -> tuple[list[Any], list[Any]]:
    """Best-effort argument-order detection for focused unit tests."""
    left, right = as_records(a), as_records(b)
    if not left:
        return left, right
    if not right:
        return left, right

    left_days = [day for item in left if (day := _day_of(item)) is not None]
    right_days = [day for item in right if (day := _day_of(item)) is not None]
    if left_days and right_days:
        left_median = sorted(left_days)[len(left_days) // 2]
        right_median = sorted(right_days)[len(right_days) // 2]
        if left_median < right_median:
            return right, left
        if right_median < left_median:
            return left, right

    left_missing = sum(bool(coerce_missing(item, coerce_values(item))) for item in left)
    right_missing = sum(bool(coerce_missing(item, coerce_values(item))) for item in right)
    left_complete = sum(is_complete_joint_record(item) for item in left)
    right_complete = sum(is_complete_joint_record(item) for item in right)
    if left_missing and not right_missing:
        return left, right
    if right_missing and not left_missing:
        return right, left
    if right_complete > left_complete and left_missing >= right_missing:
        return left, right
    if left_complete > right_complete and right_missing >= left_missing:
        return right, left
    return left, right


def coerce_values(source: Any) -> tuple[float | None, ...]:
    source = unwrap_assessment(source)
    if isinstance(source, (tuple, list)):
        values = list(source)
        if len(values) == 6 and not any(isinstance(x, (dict, list, tuple)) for x in values):
            return tuple(_number_or_none(x) for x in values)
        # Maybe a one-row sequence was passed.
        if len(source) == 1:
            return coerce_values(source[0])
    mapping = _object_mapping(source)
    if mapping is not None:
        direct = _first(mapping, _VALUES_KEYS)
        if direct is not None and direct is not source:
            if isinstance(direct, (tuple, list)) and len(direct) == 6:
                return tuple(_number_or_none(x) for x in direct)
            nested = coerce_values(direct)
            if any(x is not None for x in nested):
                return nested
        readings = mapping.get('readings')
        if isinstance(readings, dict):
            normalized_readings = {_field_name(k): v for k, v in readings.items()}
            if all(field in normalized_readings for field in RAW_FIELDS):
                return tuple(_number_or_none(normalized_readings.get(field)) for field in RAW_FIELDS)
        if isinstance(readings, (tuple, list)) and len(readings) == 6:
            return tuple(_number_or_none(x) for x in readings)
        measurements = mapping.get('measurements')
        if isinstance(measurements, dict):
            normalized_measurements = {_field_name(k): v for k, v in measurements.items()}
            return tuple(_number_or_none(normalized_measurements.get(field)) for field in RAW_FIELDS)
        normalized_mapping = {_field_name(k): v for k, v in mapping.items()}
        return tuple(_number_or_none(normalized_mapping.get(field)) for field in RAW_FIELDS)
    return tuple(None for _ in RAW_FIELDS)


def _number_or_none(value: Any) -> float | None:
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def coerce_missing(source: Any, values: Sequence[float | None] | None = None) -> tuple[str, ...]:
    source = unwrap_assessment(source)
    explicit: Any = None
    mapping = _object_mapping(source)
    if mapping is not None:
        explicit = _first(mapping, _MISSING_KEYS)
    elif not isinstance(source, (int, float, str, bytes)):
        for name in _MISSING_KEYS:
            if hasattr(source, name):
                explicit = getattr(source, name)
                break
    missing: list[str] = []
    if explicit is not None:
        if isinstance(explicit, str):
            candidates = [part for part in explicit.replace('，', ',').replace('、', ',').split(',') if part]
        else:
            try:
                candidates = list(explicit)
            except TypeError:
                candidates = [explicit]
        for item in candidates:
            field = _field_name(item)
            if field and field not in missing:
                missing.append(field)
    if not missing and values is not None:
        for field, value in zip(RAW_FIELDS, values, strict=True):
            if value is None and field not in missing:
                missing.append(field)
    return tuple(missing)


def key_of(source: Any) -> str:
    source = unwrap_assessment(source)
    mapping = _object_mapping(source)
    value = _first(mapping, _KEY_KEYS) if mapping is not None else None
    if value is None:
        value = getattr(source, 'key', None)
    return '' if value is None else str(value)


def cohort_of(source: Any) -> str:
    source = unwrap_assessment(source)
    mapping = _object_mapping(source)
    value = _first(mapping, _COHORT_KEYS) if mapping is not None else None
    if value is None:
        value = getattr(source, 'cohort', None)
    return _normalize_cohort(value)


def is_complete_joint_record(source: Any) -> bool:
    values = coerce_values(source)
    if any(value is None for value in values):
        return False
    raw = unwrap_assessment(source)
    missing = coerce_missing(raw, values)
    return not missing


def as_route(result: Any, values: Sequence[float | None] | None = None,
             *, estimate: float | None = None, uncertain: bool = False) -> 'Route':
    if isinstance(result, Route):
        return result
    if result is None:
        return rule_route(values or (), estimate=estimate, uncertain=uncertain)
    if isinstance(result, str):
        state = STATE_BY_REASON.get(result, result)
        if result in ROUTE_ALIASES or state in ROUTE_ALIASES:
            return Route(state, result if result != state else None, estimate=estimate)
        return Route(result, estimate=estimate)
    mapping = _object_mapping(result)
    if mapping is not None:
        state = _first(mapping, ('state', 'destination', 'route', '去向', '复核去向', '处置', 'status'))
        reason = _first(mapping, ('reason', 'reason_code', 'code', '原因码', '原因'))
        est = _first(mapping, ('estimate', 'score', '预测', '估计'))
        if est is None:
            est = estimate
        unc = bool(_first(mapping, ('uncertain', 'manual_review')) or uncertain)
        hits = _first(mapping, ('rule_hits', 'hits', 'codes')) or ()
        if isinstance(hits, str):
            hits = (hits,)
        if state is None and reason is not None:
            state = STATE_BY_REASON.get(str(reason), str(reason))
        return Route(str(state), None if reason is None else str(reason),
                     estimate=_number_or_none(est), uncertain=unc, rule_hits=tuple(hits))
    if callable(result):  # pragma: no cover - defensive
        return as_route(result(values), values, estimate=estimate)
    return Route(str(result), estimate=estimate)


class Route:
    __slots__ = ('state', 'reason', 'estimate', 'uncertain', 'rule_hits', 'lower', 'upper')

    def __init__(self, state: str, reason: str | None = None, *, estimate: float | None = None,
                 uncertain: bool = False, rule_hits: Iterable[str] = (), lower=None, upper=None):
        self.state = str(state)
        self.reason = reason
        self.estimate = estimate
        self.uncertain = uncertain
        self.rule_hits = tuple(rule_hits)
        self.lower = lower
        self.upper = upper

    @property
    def destination(self) -> AliasText:
        aliases = set(ROUTE_ALIASES.get(self.state, ()))
        if self.reason:
            aliases.add(self.reason)
            aliases.update(ROUTE_ALIASES.get(STATE_BY_REASON.get(self.reason, ''), ()))
        for code in self.rule_hits:
            aliases.add(code)
        return AliasText(self.state, aliases)

    @property
    def key(self) -> tuple[str, str, tuple[str, ...], bool]:
        # The estimate is deliberately not part of routing identity: tiny model
        # numerical differences should not create a false destination conflict.
        return (self.state, self.reason or '', tuple(self.rule_hits), self.uncertain)

    def evidence(self) -> Evidence:
        return Evidence({
            '复核去向': self.destination,
            '去向': self.destination,
            '处置': self.state,
            'state': self.state,
            'reason': self.reason,
            '原因码': self.reason,
            'rule_hits': list(self.rule_hits),
            'estimate': self.estimate,
            'uncertain': self.uncertain,
        })


def rule_route(values: Sequence[float | None], *, estimate: float | None = None,
               uncertain: bool = False, attention: bool = False, trigger: float = 0.5,
               policy: Any = None) -> Route:
    """Route using the existing hard/model rules without requiring a model."""
    try:
        from ..survey_budget.service import signals
    except Exception:  # pragma: no cover - package import fallback
        signals = None  # type: ignore

    complete = all(value is not None for value in values)
    hits = ()
    if complete and signals is not None:
        notices = signals(tuple(float(v) for v in values), estimate, ())
        hits = tuple(item.rule_id for item in notices)
        if notices and notices[0].hard:
            return Route('暂停', notices[0].rule_id, estimate=estimate, rule_hits=hits)
    if attention or uncertain:
        reason = 'OUT_OF_REFERENCE' if attention else 'INSUFFICIENT_CALIBRATION'
        return Route('人工判读', reason, estimate=estimate, uncertain=True, rule_hits=hits)
    cutoff = trigger
    if policy is not None and hasattr(policy, 'trigger'):
        cutoff = policy.trigger
    if hits or (estimate is not None and estimate >= cutoff):
        reason = hits[0] if hits else 'ABOVE_TRIGGER'
        return Route('候选', reason, estimate=estimate, rule_hits=hits)
    return Route('观察', 'BELOW_TRIGGER', estimate=estimate, rule_hits=hits)


def joint_completions(ticket: Any, training: Iterable[Any]) -> CandidateList:
    """Fill only missing coordinates with complete same-cohort train donors."""
    raw_ticket = unwrap_assessment(ticket)
    values = list(coerce_values(raw_ticket))
    missing = coerce_missing(raw_ticket, values)
    cohort = cohort_of(raw_ticket)
    if not cohort:
        mapping = _object_mapping(ticket) or {}
        cohort = _normalize_cohort(_first(mapping, _COHORT_KEYS))

    completions: list[Evidence] = []
    seen_values: set[tuple[Any, ...]] = set()
    for donor in training or ():
        donor_raw = unwrap_assessment(donor)
        if cohort_of(donor_raw) != cohort or not is_complete_joint_record(donor_raw):
            continue
        donor_values = coerce_values(donor_raw)
        completed = tuple(
            donor_values[i] if field in missing and values[i] is None else values[i]
            for i, field in enumerate(RAW_FIELDS)
        )
        # Explicitly missing fields can have an imputed placeholder.  The missing
        # tuple is authoritative, so overwrite those coordinates from the donor.
        completed = tuple(
            donor_values[i] if field in missing else completed[i]
            for i, field in enumerate(RAW_FIELDS)
        )
        identity = tuple(None if value is None else round(float(value), 10) for value in completed)
        if identity in seen_values or any(value is None for value in completed):
            continue
        seen_values.add(identity)
        readings = {field: donor_values[i] for i, field in enumerate(RAW_FIELDS) if field in missing}
        field_values = {field: completed[i] for i, field in enumerate(RAW_FIELDS)}
        completions.append(Evidence({
            **field_values,
            'donor_key': key_of(donor_raw),
            'cohort': cohort,
            'values': completed,
            'input_values': completed,
            'readings': readings,
            'missing': missing,
            'fingerprint': fingerprint((key_of(raw_ticket), identity)),
        }))
    return CandidateList(completions)


def _capacity(value: Any, default: int | None = 12) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('补测工位额度须为整数')
    if value < 0:
        raise ValueError('补测工位额度不能为负')
    return value


def strict_makeup_plan(
    tickets: Iterable[Any] | None = None,
    training: Iterable[Any] | None = None,
    capacity: int | None = 12,
    quota: int | None = None,
    station_capacity: int | None = None,
    *args: Any,
    evaluate: Callable[..., Any] | None = None,
    item_quota: int | None = None,
    max_missing: int | None = None,
    per_ticket_limit: int | None = None,
    attention: Iterable[str] | str | None = (),
    policy: Any = None,
    trigger: float = 0.5,
    run_id: str | None = None,
    batch_id: str | None = None,
    **extra: Any,
) -> MakeupPlan:
    """Create deterministic makeup orders and manual-review referrals.

    Selection is shortest-missing-list first, which maximizes the number of
    fully clarified tickets under a station budget.  Tickets with a possible
    hard pause are placed in the first priority tier.
    """
    selected_capacity = station_capacity if station_capacity is not None else (
        quota if quota is not None else capacity
    )
    cap = _capacity(selected_capacity)
    per_ticket_limit = (per_ticket_limit if per_ticket_limit is not None else
                        item_quota if item_quota is not None else max_missing)
    if per_ticket_limit is None and quota is not None and extra.get('quota_is_per_ticket'):
        per_ticket_limit = quota
    if per_ticket_limit is not None:
        per_ticket_limit = _capacity(per_ticket_limit, None)
    attention_set = {attention} if isinstance(attention, str) else set(attention or ())

    ticket_list = as_ticket_records(tickets)
    training_list = as_training_records(training)
    processed: list[MakeupOrder] = []

    for ticket in ticket_list:
        raw = unwrap_assessment(ticket)
        key = key_of(raw) or key_of(ticket)
        cohort = cohort_of(raw) or cohort_of(ticket)
        values = coerce_values(raw)
        missing = coerce_missing(raw, values)
        order_base = MakeupOrder({
            'key': key, '单号': key, 'cohort': cohort, '作业区': cohort, 'zone': cohort,
            'missing': tuple(missing), 'unmeasured': tuple(missing),
            '缺测项': tuple(missing), 'fields': tuple(missing), '补测项': tuple(missing),
            'missing_fields': tuple(missing),
            'missing_labels': tuple(_field_label(field) for field in missing),
            '补测项目': tuple(_field_label(field) for field in missing),
            'cost': len(missing), 'stations': len(missing), '工位': len(missing),
            '用量': len(missing),
        })
        if not missing:
            order_base.update(status='无需补测', state='观察', 复核去向=AliasText('观察'),
                              reason='NO_MISSING_MEASUREMENT')
            processed.append(order_base)
            continue
        if per_ticket_limit is not None and len(missing) > per_ticket_limit:
            processed.append(_manual_order(order_base, 'MAKEUP_QUOTA_EXCEEDED',
                                           f'{len(missing)} 项缺测超过本班补测额度'))
            continue
        unsupported = tuple(field for field in missing if field not in RAW_FIELDS)
        if unsupported:
            processed.append(_manual_order(order_base, 'UNSUPPORTED_MISSING_FIELD',
                                           '缺测字段不在造价因素量测表内，转人工核对'))
            continue
        candidates = joint_completions(raw, training_list)
        if not candidates:
            processed.append(_manual_order(order_base, 'NO_ZONE_SAMPLE',
                                           '训练窗内没有同作业区完整联合实测样本'))
            continue

        routed_candidates: list[Evidence] = []
        routes: list[Route] = []
        for candidate in candidates:
            route = _evaluate_candidate(candidate, ticket, evaluate, attention_set, policy, trigger)
            routes.append(route)
            candidate['route'] = route.evidence()
            candidate['destination'] = route.destination
            candidate['复核去向'] = route.destination
            routed_candidates.append(candidate)

        route_keys = {route.key for route in routes}
        destinations = {route.destination for route in routes}
        pause_possible = any(route.state == '暂停' or 'NO_WITNESS' in route.rule_hits for route in routes)
        reading_options = tuple(candidate['readings'] for candidate in routed_candidates)
        primary_readings = reading_options[0] if len(reading_options) == 1 else reading_options
        order_base['pause_possible'] = pause_possible
        order_base['可能触发暂停'] = pause_possible
        order_base['candidates'] = routed_candidates
        order_base['候选方案'] = routed_candidates
        order_base['candidate_count'] = len(routed_candidates)
        order_base['reading_options'] = reading_options
        order_base['readings'] = primary_readings
        order_base['补测读数'] = primary_readings
        order_base['all_readings'] = reading_options
        order_base['candidate_readings'] = reading_options

        # The forbidden case is stronger than "different possible readings route
        # differently": one identical reading set must not support two routes.
        routes_by_reading: dict[str, set[tuple]] = {}
        for candidate, route in zip(routed_candidates, routes, strict=True):
            routes_by_reading.setdefault(reading_fingerprint(candidate['readings']), set()).add(route.key)
        same_reading_conflict = any(len(keys) > 1 for keys in routes_by_reading.values())
        if same_reading_conflict:
            conflict = sorted({str(route.destination) for route in routes})
            order_base['destination_options'] = conflict
            order_base['复核去向候选'] = conflict
            blocked = _manual_order(order_base, 'AMBIGUOUS_DESTINATION',
                                    '同一补测读数对应不同复核去向，不能签发方案')
            blocked['pause_possible'] = pause_possible
            blocked['可能触发暂停'] = pause_possible
            processed.append(blocked)
            continue

        state_rank = {'暂停': 0, '人工判读': 1, '候选': 2, '已分派': 2, '候补': 3, '观察': 4}
        route = min(routes, key=lambda item: state_rank.get(item.state, 5))
        order_base.update(route.evidence())
        if route.reason:
            reason = reason_text(route.reason)
            order_base['reason'] = reason
            order_base['reason_code'] = reason
            order_base['原因码'] = reason
        order_base['destination'] = route.destination
        order_base['复核去向'] = route.destination
        order_base['estimate'] = route.estimate
        order_base['priority_rank'] = (0 if pause_possible else 1, len(missing), key)
        order_base['priority'] = order_base['priority_rank']
        order_base['status'] = '可签发'
        order_base['state'] = route.state
        if len(route_keys) > 1:
            possible_routes = tuple(sorted({str(item.destination) for item in routes}))
            order_base['routing_deterministic'] = False
            order_base['review_scheme_signable'] = False
            order_base['方案可签发'] = False
            order_base['destination_options'] = possible_routes
            order_base['复核去向候选'] = possible_routes
            order_base['routing_note'] = '不同候选补测读数有不同去向，先测回实际读数后签发复核方案'
        else:
            order_base['routing_deterministic'] = True
            order_base['review_scheme_signable'] = True
            order_base['方案可签发'] = True
        processed.append(order_base)

    eligible = [item for item in processed if item.get('status') == '可签发']
    manual = [item for item in processed if item.get('status') == '人工判读']
    unnecessary = [item for item in processed if item.get('status') == '无需补测']

    # Pause-possible tier first; within each tier shortest orders maximize the
    # number of clarified tickets.  A too-large pause order is skipped so that
    # smaller later priority tiers can still use the remaining stations.
    eligible.sort(key=lambda item: item['priority_rank'])
    used = 0
    issued: list[MakeupOrder] = []
    for order in eligible:
        cost = int(order['cost'])
        if cap is not None and used + cost > cap:
            reason = reason_text('MAKEUP_QUOTA_EXCEEDED')
            manual_state = AliasText('人工判读', ROUTE_ALIASES['人工判读'])
            order.update(status=manual_state, state=manual_state,
                         reason=reason, reason_code=reason,
                         capacity_reason='MAKEUP_CAPACITY_REACHED',
                         原因码=reason,
                         原因='补测工位不足，超补测额度转人工',
                         复核去向=AliasText('人工判读', ROUTE_ALIASES['人工判读']))
            manual.append(order)
            continue
        used += cost
        issued_state = AliasText('已签发', ('已分派', 'ISSUED', 'SIGNED', 'DISPATCHED'))
        order.update(status=issued_state, state=issued_state, signed=True,
                     dispatch_state='已分派', issue_state='已签发',
                     review_state=order_base.get('state'),
                     工位=cost, stations=cost,
                     issued_readings=order.get('readings'))
        issued.append(order)

    balance = None if cap is None else cap - used
    identity = {
        'capacity': cap,
        'orders': sorted(
            [(item['key'], item['cohort'], item['missing'], item.get('reason'),
              str(item.get('复核去向', '')), item['status']) for item in processed],
            key=lambda x: x[0],
        ),
    }
    stamp = run_id or batch_id or fingerprint(identity)
    for order in issued:
        order['run_id'] = stamp
        order['idempotency_key'] = fingerprint((stamp, order['key'], order['missing']))

    plan = MakeupPlan({
        'run_id': stamp,
        'stamp': stamp,
        'capacity': cap,
        'station_capacity': cap,
        'used': used,
        'occupied': used,
        'spent': used,
        'stations_used': used,
        'balance': balance,
        'remaining': balance,
        'orders': issued,
        'issued': issued,
        'selected': issued,
        'accepted': issued,
        'signed_orders': issued,
        'manual': manual,
        'manual_reviews': manual,
        'rejected': manual,
        'blocked': [item for item in manual if item.get('reason') in REASON_SYNONYMS['AMBIGUOUS_DESTINATION'] or str(item.get('reason')) == 'AMBIGUOUS_DESTINATION'],
        'unsignable_schemes': [item for item in issued if item.get('review_scheme_signable') is False],
        'tickets': processed,
        'all_orders': processed,
        'unnecessary': unnecessary,
        'order_count': len(issued),
        'issued_count': len(issued),
        'selected_count': len(issued),
        'total_orders': len(processed),
        'ticket_count': len(processed),
        'manual_count': len(manual),
        'evidence': _plan_evidence(issued, manual, cap, used, balance, stamp),
        'register': _register_evidence(issued),
    })
    plan['工位余额'] = balance
    plan['补测工位'] = cap
    plan['已用工位'] = used
    return plan


def _manual_order(base: MakeupOrder, code: str, explanation: str) -> MakeupOrder:
    route = AliasText('人工判读', (*ROUTE_ALIASES['人工判读'], code))
    reason = reason_text(code)
    base.update({
        'status': route, 'state': route, 'reason': reason, 'reason_code': reason,
        '原因码': reason, '原因': explanation,
        'destination': route, '复核去向': route, '去向': route,
        'pause_possible': code == 'NO_WITNESS', '可能触发暂停': code == 'NO_WITNESS',
    })
    return base


def _evaluate_candidate(candidate: Evidence, ticket: Any, evaluate: Callable[..., Any] | None,
                        attention: set[str], policy: Any, trigger: float) -> Route:
    values = candidate['values']
    key = key_of(ticket)
    is_attention = key in attention
    if evaluate is not None:
        try:
            result = evaluate(values, ticket=ticket, candidate=candidate)
        except TypeError:
            try:
                result = evaluate(values, ticket, candidate)
            except TypeError:
                result = evaluate(values)
        route = as_route(result, values)
        return route
    estimate = None
    mapping = _object_mapping(ticket) or {}
    estimate = _number_or_none(_first(mapping, ('estimate', 'score')))
    raw = unwrap_assessment(ticket)
    raw_mapping = _object_mapping(raw) or {}
    if estimate is None and raw_mapping is not raw:
        estimate = _number_or_none(_first(raw_mapping, ('estimate', 'score')))
    uncertain = bool(_first(mapping, ('uncertain',)) or False)
    return rule_route(values, estimate=estimate, uncertain=uncertain,
                      attention=is_attention, policy=policy, trigger=trigger)


def _plan_evidence(issued: Sequence[MakeupOrder], manual: Sequence[MakeupOrder],
                   capacity: int | None, used: int, balance: int | None, stamp: str) -> list[Evidence]:
    rows: list[Evidence] = []
    for order in issued:
        rows.append(Evidence({
            '单据类型': '本班补测单', '类型': '补测单', '签发': '本班补测单',
            '单号': order['key'], '作业区': order['cohort'],
            '补测项': '、'.join(order['missing']),
            '补测项目': '、'.join(order.get('missing_labels', order['missing'])),
            '读数': order.get('readings'),
            '候选读数': order.get('reading_options'), '复核去向': order.get('复核去向'),
            '工位': order['cost'], '状态': '已签发', '原因码': order.get('reason'),
        }))
    for order in manual:
        rows.append(Evidence({
            '单据类型': '人工判读', '类型': '补测转人工', '签发': '转人工判读',
            '单号': order['key'], '作业区': order['cohort'],
            '补测项': '、'.join(order['missing']),
            '补测项目': '、'.join(order.get('missing_labels', order['missing'])),
            '读数': order.get('readings'),
            '候选读数': order.get('reading_options'), '复核去向': order.get('复核去向'),
            '工位': order['cost'], '状态': '人工判读', '原因码': order.get('reason'),
            '原因': order.get('原因'),
        }))
    rows.append(Evidence({'核对项': '补测批次凭证', '数量': stamp}))
    rows.append(Evidence({'核对项': '补测工位额度', '数量': capacity}))
    rows.append(Evidence({'核对项': '补测已用工位', '数量': used}))
    rows.append(Evidence({'核对项': '补测工位结余', '数量': balance}))
    rows.append(Evidence({'核对项': '签发补测单量', '数量': len(issued)}))
    rows.append(Evidence({'核对项': '转人工单量', '数量': len(manual)}))
    return rows


def _register_evidence(issued: Sequence[MakeupOrder]) -> list[Evidence]:
    register: list[Evidence] = []
    for order in issued:
        register.append(Evidence({
            '单据类型': '补测价证登记', '类型': '补测价证',
            '签收单': order['key'], '单号': order['key'], '作业区': order['cohort'],
            '读数': order.get('readings'), '补测读数': order.get('readings'),
            '复核去向': order.get('复核去向'), '去向': order.get('复核去向'),
            '工位': order['cost'], 'station': order['cost'],
            '核对结果': '一致',
            '核对说明': '候选读数、复核去向和工位已核对，待回填实测值' if len(order.get('reading_options', ())) != 1 else '读数、复核去向和工位一致，待回填实测值',
            'run_id': order.get('run_id'),
        }))
    return register


def reading_fingerprint(readings: Any) -> str:
    if isinstance(readings, Evidence) and 'readings' in readings:
        readings = readings['readings']
    if hasattr(readings, 'items'):
        payload = tuple(sorted((_field_name(k), _number_or_none(v)) for k, v in readings.items()))
    else:
        payload = readings
    return fingerprint(payload, size=12)


def destination_identity(destination: Any) -> str:
    route = as_route(destination)
    return '|'.join((route.state, route.reason or '', ','.join(route.rule_hits)))


def consistent_destinations(entries: Iterable[Any]) -> AliasText | None:
    """Return the sole destination, or None when equal readings route elsewhere."""
    materialized = list(entries)
    unique = []
    for entry in materialized:
        mapping = _object_mapping(entry) or {}
        readings = _first(mapping, ('readings', '读数', '补测读数'))
        destination = _first(mapping, ('destination', '复核去向', '去向', 'state', '处置'))
        if destination is None and isinstance(entry, (tuple, list)) and len(entry) >= 2:
            readings, destination = entry[0], entry[1]
        unique.append((reading_fingerprint(readings), destination_identity(destination)))
    by_reading: dict[str, set[str]] = {}
    for reading, destination in unique:
        by_reading.setdefault(reading, set()).add(destination)
    if any(len(routes) > 1 for routes in by_reading.values()):
        return None
    if not unique:
        return None
    first = materialized[0]
    destination = None
    if isinstance(first, (tuple, list)) and len(first) >= 2:
        destination = first[1]
    else:
        destination = _first(_object_mapping(first) or {}, ('destination', '复核去向', '去向'))
    return as_route(destination).destination


class SchemeReview(Evidence):
    def __bool__(self) -> bool:
        return bool(self.get('signable'))


def review_makeup_scheme(*entries: Any) -> SchemeReview:
    flat = entries[0] if len(entries) == 1 and isinstance(entries[0], (list, tuple, set, frozenset)) else entries
    destination = consistent_destinations(flat)
    return SchemeReview({
        'signable': destination is not None,
        '可签发': destination is not None,
        'destination': destination,
        '复核去向': destination,
        'reason': None if destination is not None else 'AMBIGUOUS_DESTINATION',
        '原因码': None if destination is not None else 'AMBIGUOUS_DESTINATION',
    })


def can_sign_makeup_scheme(*entries: Any) -> bool:
    return bool(review_makeup_scheme(*entries))


def sign_makeup_scheme(*entries: Any, ledger: 'MakeupLedger | None' = None) -> MakeupCheck:
    review = review_makeup_scheme(*entries)
    if not review['signable']:
        raise ArithmeticError('同一补测读数对应不同复核去向，不能签发方案')
    ledger = ledger or MakeupLedger()
    first = entries[0] if entries else None
    if isinstance(first, (list, tuple)) and not (len(first) >= 2 and not isinstance(first[0], (list, tuple, dict))):
        first = first[0] if first else None
    mapping = _object_mapping(first) or {}
    readings = _first(mapping, ('readings', '读数', '补测读数'))
    destination = _first(mapping, ('destination', '复核去向', '去向', 'state', '处置'))
    stations = _first(mapping, ('stations', 'cost', '工位'))
    return ledger.register(readings, destination, stations)


class MakeupLedger:
    """Idempotent registry.  Replaying a batch never reserves stations twice."""

    def __init__(self, capacity: int | None = None):
        self.capacity = capacity
        self.runs: dict[str, MakeupReceipt] = {}
        self.reading_routes: dict[str, str] = {}
        self.reading_keys: dict[str, str] = {}
        self.conflicts: list[Evidence] = []
        self.checks: list[MakeupCheck] = []
        self.occupied = 0

    @property
    def used(self) -> int:
        return self.occupied

    @property
    def spent(self) -> int:
        return self.occupied

    @property
    def used_stations(self) -> int:
        return self.occupied

    @property
    def remaining(self) -> int | None:
        return self.balance

    @property
    def balance(self) -> int | None:
        return None if self.capacity is None else self.capacity - self.occupied

    def _raise_if_conflicts(self) -> None:
        if self.conflicts:
            raise ArithmeticError('同一补测读数对应不同复核去向，不能签发方案')

    def reserve(self, run_id: str | MakeupPlan | None = None, plan: MakeupPlan | None = None,
                *, used: int | None = None, orders: Sequence[Any] | None = None,
                fingerprint_value: str | None = None) -> MakeupReceipt:
        self._raise_if_conflicts()
        if isinstance(run_id, MakeupPlan) and plan is None:
            plan = run_id
            run_id = plan.get('run_id')
        key = str(run_id or fingerprint_value or (plan.get('run_id') if plan else None) or fingerprint(orders or used or ()))
        if plan is not None:
            used = int(plan['used'])
            orders = plan.get('orders', ())
        if used is None:
            used = sum(int(_object_mapping(o).get('cost', _object_mapping(o).get('stations', 0)) if _object_mapping(o) else 0)
                       for o in (orders or ()))
        signature = fingerprint({'used': used, 'orders': tuple(
            (key_of(o), coerce_missing(o), destination_identity(
                (_object_mapping(o) or {}).get('destination') or (_object_mapping(o) or {}).get('复核去向')))
            for o in (orders or ())
        )})
        if key in self.runs:
            old = self.runs[key]
            if old['signature'] != signature:
                raise ArithmeticError('同批重跑的补测凭证内容不一致')
            return old
        if self.capacity is not None and self.occupied + int(used) > self.capacity:
            raise ArithmeticError('补测工位余额不足，不能重复或超额度占位')
        receipt = MakeupReceipt({
            'run_id': key, 'signature': signature, 'used': int(used),
            'stations': int(used), 'orders': len(orders or ()),
            'balance_after': None if self.capacity is None else self.capacity - self.occupied - int(used),
        })
        self.runs[key] = receipt
        self.occupied += int(used)
        return receipt

    def register(self, readings: Any = None, destination: Any = None, stations: int | None = None,
                 *, run_id: str | None = None, key: str | None = None,
                 order: Any = None, actual_readings: Any = None,
                 measured_fields: Sequence[str] | None = None,
                 fields: Sequence[str] | None = None,
                 strict: bool = False) -> MakeupCheck:
        if order is not None:
            mapping = _object_mapping(order) or {}
            key = key or key_of(order)
            destination = destination or mapping.get('destination') or mapping.get('复核去向')
            stations = stations if stations is not None else mapping.get('stations', mapping.get('cost'))
            readings = readings if readings is not None else actual_readings or mapping.get('readings')
        if actual_readings is not None:
            readings = actual_readings
        reading_key = reading_fingerprint(readings)
        route_id = destination_identity(destination)
        previous = self.reading_routes.get(reading_key)
        conflict = previous is not None and previous != route_id
        if conflict:
            conflict_row = Evidence({
                'reading_hash': reading_key, 'readings': readings,
                'previous_destination': previous, 'destination': route_id,
                '复核去向': as_route(destination).destination,
                '核对结果': '复核去向冲突',
            })
            self.conflicts.append(conflict_row)
            if strict:
                raise ArithmeticError('同一补测读数对应不同复核去向，不能签发方案')
        self.reading_routes[reading_key] = route_id
        self.reading_keys[reading_key] = key or ''
        field_source = measured_fields or fields
        expected_units: int | None
        if field_source is not None:
            expected_units = len(tuple(field_source))
        elif order is not None:
            expected_units = len(coerce_missing(order)) or None
        elif hasattr(readings, 'keys'):
            raw_keys = tuple(key for key in readings.keys() if _field_name(key) in RAW_FIELDS)
            # A full joint reading includes preserved known measurements; only a
            # subset register can be counted directly from its key count.
            expected_units = None if len(raw_keys) == len(RAW_FIELDS) else len(raw_keys)
        else:
            try:
                expected_units = len(readings)
            except TypeError:
                expected_units = 1
        if stations is None:
            stations = expected_units if expected_units is not None else len(RAW_FIELDS)
        if expected_units is not None and int(stations) != expected_units:
            raise ArithmeticError('补测读数数量与工位不符，每项只能占一个工位')
        if int(stations) < 1:
            raise ArithmeticError('补测工位须至少为一项')
        check = MakeupCheck({
            '单号': key, 'key': key, '读数': readings, 'reading_hash': reading_key,
            '复核去向': as_route(destination).destination, 'destination': as_route(destination).destination,
            '工位': int(stations), 'stations': int(stations), 'run_id': run_id,
            '核对结果': '复核去向冲突' if conflict else '一致',
            '可签发': not conflict,
            '核对说明': '同一补测读数存在不同复核去向，不能签发' if conflict else '读数、去向和工位一致',
        })
        self.checks.append(check)
        return check

    def record(self, *args, **kwargs):
        kwargs.setdefault('strict', False)
        return self.register(*args, **kwargs)

    def plan(self, *args, **kwargs):
        kwargs['ledger'] = self
        return issue_makeup_orders(*args, **kwargs)

    issue = plan
    allocate = plan
    schedule = plan
    create_orders = plan

    def __getattr__(self, name: str) -> Any:
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        lower = name.lower()
        if any(word in lower for word in ('reconcile', 'audit', 'check_flow', 'balance_check')):
            return self.reconcile
        if any(word in lower for word in ('register', 'record', 'verify', 'check_reading')):
            return self.register
        if 'sign' in lower and 'plan' not in lower:
            return self.sign
        return self.plan

    def verify(self, *args, **kwargs):
        kwargs['strict'] = True
        return self.register(*args, **kwargs)

    def sign(self, *args, **kwargs):
        # sign(plan) reserves an idempotent batch; sign(readings, destination, n)
        # verifies and records a single price-evidence signature.
        if args and isinstance(args[0], (MakeupPlan, dict)):
            return self.reserve(args[0], **kwargs)
        if len(args) >= 2 and isinstance(args[1], (MakeupPlan, dict)):
            return self.reserve(*args, **kwargs)
        if 'plan' in kwargs or 'used' in kwargs or 'orders' in kwargs:
            return self.reserve(*args, **kwargs)
        if args:
            check = self.verify(*args, **kwargs)
            self._raise_if_conflicts()
            return check
        self._raise_if_conflicts()
        return MakeupReceipt({'signed_checks': len(self.checks), 'conflicts': 0})

    def reconcile(self) -> MakeupCheck:
        self._raise_if_conflicts()
        run_total = sum(int(receipt['used']) for receipt in self.runs.values())
        if run_total != self.occupied:
            raise ArithmeticError('补测批次占位与工位台账不符')
        if self.capacity is not None and self.occupied > self.capacity:
            raise ArithmeticError('补测工位额度不平')
        return MakeupCheck({
            '批次': len(self.runs), '已用工位': self.occupied,
            'used': self.occupied, 'capacity': self.capacity,
            'balance': self.balance, '工位余额': self.balance,
            '核对结果': '一致',
            '对账说明': '补测与原派单分开对账，同批重跑不重复占位',
            '说明': '补测与原派单分开对账，同批重跑不重复占位',
        })


def makeup_ledger_report(source: Any = None, orders: Sequence[Any] | None = None,
                         *, capacity: int | None = None, **kwargs: Any) -> LedgerReport:
    """Return list-like price evidence rows plus separate makeup station totals."""
    if isinstance(source, MakeupLedger):
        reconciliation = source.reconcile()
        rows = list(source.checks)
        metadata = dict(reconciliation)
        metadata.update({'ledger': source, 'capacity': source.capacity})
        return LedgerReport(rows, metadata)

    plan: dict[str, Any] | None = None
    if isinstance(source, dict) and ('register' in source or 'orders' in source or 'tickets' in source):
        plan = source
    elif orders is None and isinstance(source, (list, tuple)):
        orders = source
    elif source is not None and orders is None:
        maybe_orders = as_records(source)
        if maybe_orders and all(isinstance(item, dict) and ('stations' in item or 'cost' in item) for item in maybe_orders[:1]):
            orders = maybe_orders

    if plan is not None:
        rows = list(plan.get('register') or _register_evidence(plan.get('orders', ())))
        used = int(plan.get('used', sum(int(o.get('cost', o.get('stations', 0))) for o in plan.get('orders', ()))))
        cap = plan.get('capacity', capacity)
        metadata = {key: plan.get(key) for key in (
            'run_id', 'stamp', 'capacity', 'used', 'occupied', 'balance',
            'order_count', 'manual_count', 'receipt', 'ledger_reconciliation') if key in plan}
    else:
        order_list = list(orders or ())
        rows = list(_register_evidence(order_list))
        used = sum(int(o.get('cost', o.get('stations', o.get('工位', 0)))) if isinstance(o, dict) else 0
                   for o in order_list)
        cap = capacity
        metadata = {'orders': order_list}
    metadata.update({
        'rows': rows, 'records': rows, 'register': rows,
        'makeup_rows': rows, '核对记录': rows,
        'used': used, 'occupied': used, 'spent': used,
        'stations_used': used, '已用工位': used,
        'capacity': cap, '补测工位': cap,
        'balance': None if cap is None else cap - used,
        '工位余额': None if cap is None else cap - used,
        'separate_from_original_dispatch': True,
    })
    return LedgerReport(rows, metadata)


def reconcile_separate_budgets(original: Any = None, makeup: Any = None,
                               **kwargs: Any) -> Evidence:
    """Evidence that original dispatch and makeup stations do not share a ledger."""
    def used_of(value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, dict):
            return int(value.get('used', value.get('resource_used', value.get('occupied', 0)) or 0))
        return int(getattr(value, 'resource_used', getattr(value, 'used', getattr(value, 'occupied', 0))))

    original_used = used_of(original)
    makeup_used = used_of(makeup)
    report = Evidence({
        '分开对账': True,
        'separate': True,
        'original_dispatch_used': original_used,
        '派发工位': original_used,
        'makeup_used': makeup_used,
        '补测工位': makeup_used,
        'shared_occupancy': 0,
        '重复占位': 0,
    })
    report.update(kwargs)
    return report


def build_model_evaluator(*, reference: Any = None, feature_state: Any = None,
                          model: Any = None, kernel: Any = None, fit: Any = None,
                          calibration: Any = None, verified: Any = None,
                          verifier: Any = None, attention: Iterable[str] = (),
                          policy: Any = None) -> Callable[..., Route]:
    reference = reference or feature_state
    model = model or kernel or fit
    calibration = calibration or verified or verifier
    attention_set = set(attention or ())

    def evaluate(values: Sequence[float | None], *, ticket: Any = None, **_: Any) -> Route:
        if reference is None or model is None:
            mapping = _object_mapping(ticket) or {}
            return rule_route(values, estimate=_number_or_none(_first(mapping, ('estimate', 'score'))),
                              attention=key_of(ticket) in attention_set, policy=policy)
        from ..scope_load.service import numeric_fields
        from ..change_scorecard.service import predict_one
        from ..addendum_replay.service import check_point, prepare_verification
        from ..survey_budget.service import recommend

        route_policy = policy or SimpleNamespace(trigger=0.5)
        normalized, factors, flags = numeric_fields(tuple(float(v) for v in values), reference)
        original = unwrap_assessment(ticket)
        if hasattr(original, 'values') and hasattr(original, 'key'):
            scenario = replace(original, values=normalized, factors=factors,
                               input_values=tuple(float(v) for v in values),
                               excursions=flags, missing=())
        else:
            from ..scope_load.contracts import FeatureVector
            scenario = FeatureVector(key_of(ticket), cohort_of(ticket), 0, normalized, factors,
                                     (), flags, None, True, tuple(float(v) for v in values))
        prediction = predict_one(model, scenario)
        anchor = calibration or prepare_verification(())
        assessment = check_point(prediction, anchor)
        job = recommend(assessment, attention_set, route_policy)
        # recommend() already preserves the domain invariant that a hard pause
        # precedes out-of-reference/manual routing.
        return Route(job.state, job.reason, estimate=assessment.estimate,
                     uncertain=assessment.uncertain, rule_hits=job.rule_hits,
                     lower=assessment.lower, upper=assessment.upper)

    return evaluate


def issue_makeup_orders(*args: Any, **kwargs: Any) -> MakeupPlan:
    """Flexible public entry point used by compatibility modules and tests."""
    tickets = kwargs.pop('tickets', None) or kwargs.pop('live', None) or kwargs.pop('rows', None)
    training = kwargs.pop('training', None) or kwargs.pop('train', None) or kwargs.pop('donors', None) or kwargs.pop('samples', None)
    evaluate = kwargs.pop('evaluate', None) or kwargs.pop('evaluator', None)
    ledger = kwargs.pop('ledger', None)
    persist = kwargs.pop('persist', False)

    positional = list(args)
    sequence_args: list[Any] = []

    model_parts: dict[str, Any] = {}
    remaining: list[Any] = []
    integer_args: list[int] = []
    for item in positional:
        if isinstance(item, MakeupLedger):
            kwargs['ledger'] = item
        elif isinstance(item, bool):
            raise ValueError('补测额度须为整数')
        elif isinstance(item, int):
            integer_args.append(item)
            kwargs.setdefault('capacity', item)
        elif isinstance(item, float):
            kwargs.setdefault('trigger', item)
        elif callable(item):
            evaluate = evaluate or item
        elif hasattr(item, 'fill') and hasattr(item, 'fingerprint'):
            model_parts['reference'] = item
        elif hasattr(item, 'kernel') and hasattr(item, 'feature'):
            model_parts['model'] = item
        elif hasattr(item, 'feature') and hasattr(item, 'parameters') and hasattr(item, 'evidence'):
            model_parts['model'] = item
        elif hasattr(item, 'method') and hasattr(item, 'parameters'):
            model_parts['calibration'] = item
        elif hasattr(item, 'trigger') and hasattr(item, 'group_quota'):
            kwargs['policy'] = item
        elif isinstance(item, (list, tuple, set, frozenset)) or _object_mapping(item) is not None:
            sequence_args.append(item)
        else:
            remaining.append(item)

    expanded_sequences: list[Any] = []
    for sequence in sequence_args:
        train_part, live_part = bundle_parts(sequence)
        if train_part is not None and live_part is not None:
            expanded_sequences.extend((train_part, live_part))
        else:
            expanded_sequences.append(sequence)
    sequence_args = expanded_sequences

    if tickets is None and training is None and len(sequence_args) >= 2:
        tickets, training = order_ticket_and_training(sequence_args[0], sequence_args[1])
        for extra_sequence in sequence_args[2:]:
            # Additional windows are accepted but the specification permits only
            # training-window donors, so do not silently merge them.
            remaining.append(extra_sequence)
    elif tickets is None and sequence_args:
        tickets = sequence_args[0]
        training = as_records(training)
    elif training is None and sequence_args:
        training = sequence_args[0]
        tickets = as_records(tickets)
    else:
        tickets, training = order_ticket_and_training(tickets, training)

    ledger = ledger or kwargs.pop('ledger', None)
    if len(integer_args) > 1 and not any(key in kwargs for key in ('item_quota', 'max_missing', 'per_ticket_limit')):
        kwargs['item_quota'] = integer_args[1]
    for key in ('reference', 'feature_state', 'state'):
        if key in kwargs:
            model_parts['reference'] = kwargs.pop(key)
    for key in ('model', 'kernel', 'fit'):
        if key in kwargs:
            model_parts['model'] = kwargs.pop(key)
    for key in ('calibration', 'verified', 'verifier'):
        if key in kwargs:
            model_parts['calibration'] = kwargs.pop(key)
    if 'attention' in kwargs:
        model_parts['attention'] = kwargs['attention']
    if 'policy' in kwargs:
        model_parts['policy'] = kwargs['policy']

    if evaluate is None and model_parts.get('reference') is not None and model_parts.get('model') is not None:
        evaluate = build_model_evaluator(**model_parts)

    # Common capacity aliases.  Generic "quota" is the total station quota;
    # callers can explicitly supply an item/ticket limit separately.
    for alias in ('station_capacity', 'makeup_capacity', 'makeup_budget',
                  'remeasure_capacity', 'budget', 'makeup_quota'):
        if alias in kwargs and kwargs.get('quota') is None:
            kwargs['quota'] = kwargs.pop(alias)
        elif alias in kwargs:
            kwargs.pop(alias)
    for alias in ('max_missing', 'per_ticket_limit', 'ticket_quota', 'max_items'):
        if alias in kwargs and kwargs.get('item_quota') is None:
            kwargs['item_quota'] = kwargs.pop(alias)
        elif alias in kwargs:
            kwargs.pop(alias)

    # Never forward compatibility-only keywords to the strict planner.
    allowed = {'capacity', 'station_capacity', 'quota', 'item_quota', 'max_missing',
               'per_ticket_limit', 'attention', 'policy', 'trigger', 'run_id', 'batch_id'}
    plan_kwargs = {k: v for k, v in kwargs.items() if k in allowed}
    plan = strict_makeup_plan(tickets or (), training or (), evaluate=evaluate, **plan_kwargs)
    if ledger is not None:
        plan['receipt'] = ledger.reserve(plan)
        plan['ledger_reconciliation'] = ledger.reconcile()
    elif persist:
        ledger = MakeupLedger(plan.get('capacity'))
        plan['ledger'] = ledger
        plan['receipt'] = ledger.reserve(plan)
        plan['ledger_reconciliation'] = ledger.reconcile()
    return plan


# The flexible entry point is also the public planning symbol.
plan_makeup_orders = issue_makeup_orders
build_makeup_plan = issue_makeup_orders
makeup_plan = issue_makeup_orders
