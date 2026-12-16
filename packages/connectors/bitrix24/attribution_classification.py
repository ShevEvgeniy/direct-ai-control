"""Explicit local evidence rules; no inferred ownership or traffic from SOURCE_ID."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .attribution_discovery import DENIED_FIELDS
from .config import ConfigError
from .quality_identifiers import code

DIMENSIONS = {
    'business_direction': frozenset(('MIKIZOL', 'TD_VZTM', 'UNKNOWN', 'CONFLICT')),
    'contact_channel': frozenset(('EMAIL', 'PHONE', 'MISSED_CALL', 'WEB_FORM', 'MESSENGER', 'MANUAL',
                                  'TECHNICAL_NOTIFICATION', 'UNKNOWN', 'CONFLICT')),
    'traffic_source': frozenset(('YANDEX_DIRECT', 'ORGANIC', 'DIRECT_TRAFFIC', 'REFERRAL', 'OTHER', 'UNKNOWN', 'CONFLICT')),
    'delivery_system': frozenset(('ROISTAT_EMAIL', 'ROISTAT_CALL', 'COMAGIC_UIS', 'WEBSITE_FORM',
                                  'BITRIX24_NATIVE', 'MANUAL', 'MULTIPLE', 'UNKNOWN')),
}
EVIDENCE = frozenset(('SPECIALIZED_FIELD', 'SITE_DOMAIN', 'RECIPIENT_ROUTE', 'FORM_ID',
    'INTEGRATION_SCENARIO', 'DEAL_CATEGORY', 'UTM', 'RESPONSIBLE', 'TECHNICAL_MARKER'))
STATUS_GROUPS = frozenset(('UNPROCESSED', 'IN_PROGRESS', 'POTENTIAL', 'QUALIFIED_CANDIDATE', 'NON_TARGET',
    'DUPLICATE', 'TECHNICAL', 'EXISTING_CUSTOMER', 'OTHER_DEPARTMENT', 'UNREACHABLE', 'PARTNER', 'UNKNOWN'))
LEGACY_CHANNEL = {'EMAIL': 'EMAIL', 'PHONE': 'PHONE', 'WEB_FORM': 'WEB_FORM', 'MESSENGER': 'MESSENGER', 'MANUAL': 'MANUAL'}


def safe_field(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,99}', value) and value not in DENIED_FIELDS


@dataclass(frozen=True)
class AttributionOptions:
    business_mapping: dict = field(default_factory=dict, repr=False)
    status_mapping: dict = field(default_factory=dict, repr=False)
    comparison_date: str | None = None
    link_control_limit: int = 0
    diagnostic_fields: tuple = ()

    def __post_init__(self):
        if not isinstance(self.business_mapping, dict) or not isinstance(self.status_mapping, dict):
            raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
        if not isinstance(self.link_control_limit, int) or isinstance(self.link_control_limit, bool) or not 0 <= self.link_control_limit <= 10:
            raise ConfigError('INVALID_LINK_CONTROL_LIMIT')
        if self.comparison_date:
            try: date.fromisoformat(self.comparison_date)
            except (ValueError, TypeError): raise ConfigError('INVALID_COMPARISON_DATE') from None
        for technical in self.diagnostic_fields:
            if not safe_field(technical) or technical == 'ASSIGNED_BY_ID':
                raise ConfigError('UNSAFE_DIAGNOSTIC_FIELD')
        rules = self.business_mapping.get('rules', [])
        if not isinstance(rules, list) or len(rules) > 200:
            raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
        for rule in rules:
            if not isinstance(rule, dict): raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
            dimension, value, kind = (rule.get(k) for k in ('dimension', 'value', 'evidence_kind'))
            if dimension not in DIMENSIONS or value not in DIMENSIONS[dimension] or kind not in EVIDENCE:
                raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
            if not isinstance(rule.get('confirmed', False), bool): raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
            conditions = rule.get('conditions', [])
            if not isinstance(conditions, list) or not 1 <= len(conditions) <= 10:
                raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
            for condition in conditions:
                if not isinstance(condition, dict) or not safe_field(condition.get('field')) or condition.get('op', 'eq') not in ('eq', 'domain'):
                    raise ConfigError('UNSAFE_DIAGNOSTIC_FIELD')
                values = condition.get('value')
                values = values if isinstance(values, list) else [values]
                if not values or any(not isinstance(v, (str, int, bool)) or isinstance(v, float) for v in values):
                    raise ConfigError('INVALID_ATTRIBUTION_MAPPING')
                if condition['field'] == 'ASSIGNED_BY_ID' and kind != 'RESPONSIBLE':
                    raise ConfigError('RESPONSIBLE_IS_ADDITIONAL_ONLY')
            if dimension in ('business_direction', 'traffic_source') and all(
                    c['field'] == 'SOURCE_ID' or 'ROISTAT' in c['field'] and 'PROJECT' in c['field'] for c in conditions):
                raise ConfigError('INSUFFICIENT_ATTRIBUTION_EVIDENCE')
        statuses = self.status_mapping.get('statuses', {})
        if not isinstance(statuses, dict): raise ConfigError('INVALID_STATUS_MAPPING')
        for key, value in statuses.items():
            if code(key, '') != key or not isinstance(value, dict) or value.get('group') not in STATUS_GROUPS or not isinstance(value.get('confirmed', False), bool):
                raise ConfigError('INVALID_STATUS_MAPPING')
        if code(self.converted_code, '') != self.converted_code:
            raise ConfigError('INVALID_STATUS_MAPPING')
        hints = self.business_mapping.get('counter_hints', {})
        if not isinstance(hints, dict) or any(k not in ('MIKIZOL', 'TD_VZTM') or not isinstance(v, dict) for k, v in hints.items()):
            raise ConfigError('INVALID_COUNTER_HINT')

    @property
    def converted_code(self):
        return self.status_mapping.get('converted_code', 'CONVERTED')

    @property
    def selected_fields(self):
        return set(self.diagnostic_fields) | {c['field'] for rule in self.business_mapping.get('rules', [])
                                             for c in rule['conditions'] if c['field'] != 'CATEGORY_ID'}

    def public_settings(self):
        return {'comparison_date': self.comparison_date, 'rule_count': len(self.business_mapping.get('rules', [])),
                'status_rule_count': len(self.status_mapping.get('statuses', {})),
                'link_control_limit': self.link_control_limit, 'extra_field_count': len(self.selected_fields),
                'converted_code': self.converted_code, 'counter_values_exported': False}


def load_mapping(path):
    if path is None:
        return {}
    try:
        result = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if not isinstance(result, dict): raise ValueError
        return result
    except (OSError, ValueError):
        raise ConfigError('INVALID_MAPPING_FILE') from None


def domain(value):
    if not isinstance(value, str): return None
    try:
        return urlsplit(value if '://' in value else 'https://' + value).hostname
    except ValueError:
        return None


def condition_matches(row, condition, deal_categories):
    raw = list(deal_categories) if condition['field'] == 'CATEGORY_ID' else row.get(condition['field'])
    values = raw if isinstance(raw, list) else [raw]
    expected = condition['value'] if isinstance(condition['value'], list) else [condition['value']]
    if condition.get('op', 'eq') == 'domain':
        return any(domain(v) is not None and domain(v) == domain(e) for v in values for e in expected)
    # Compare exact strings/integers, but never coerce True into numeric 1.
    return any(type(v) is type(e) and v == e or not isinstance(v, bool) and not isinstance(e, bool)
               and isinstance(v, (str, int)) and isinstance(e, (str, int)) and str(v) == str(e)
               for v in values for e in expected)


def classify(row, options, *, deal_categories=(), legacy_mapping=None):
    evidence = {dimension: [] for dimension in DIMENSIONS}
    for rule in options.business_mapping.get('rules', []):
        if all(condition_matches(row, condition, deal_categories) for condition in rule['conditions']):
            evidence[rule['dimension']].append((rule['value'], rule.get('confirmed', False), rule['evidence_kind']))
    previous = (legacy_mapping or {}).get(str(row.get('SOURCE_ID')))
    if previous in LEGACY_CHANNEL:
        evidence['contact_channel'].append((LEGACY_CHANNEL[previous], False, 'LEGACY_SOURCE_MAPPING'))
    result = {}
    for dimension, matches in evidence.items():
        values = {item[0] for item in matches} - {'UNKNOWN'}
        if len(values) > 1:
            value = 'MULTIPLE' if dimension == 'delivery_system' else 'CONFLICT'
            confidence = 'CONFLICT'
        elif not values:
            value, confidence = 'UNKNOWN', 'INSUFFICIENT'
        elif dimension == 'business_direction' and all(item[2] == 'RESPONSIBLE' for item in matches):
            value, confidence = 'UNKNOWN', 'INSUFFICIENT'
        else:
            value = next(iter(values))
            confidence = 'CONFIRMED' if any(item[1] and item[2] != 'RESPONSIBLE' for item in matches) else 'TENTATIVE'
        result[dimension] = {'value': value, 'confidence': confidence,
                             'evidence_kinds': sorted({item[2] for item in matches})}
    return result


def summarize_classifications(classifications):
    result = {}
    for dimension, choices in DIMENSIONS.items():
        values = Counter(item[dimension]['value'] for item in classifications)
        confidence = Counter(item[dimension]['confidence'] for item in classifications)
        result[dimension] = {'records': len(classifications),
            'counts': {choice: values[choice] for choice in sorted(choices)}, 'confidence': dict(confidence),
            'joint': {choice: {level: sum(item[dimension]['value'] == choice and item[dimension]['confidence'] == level for item in classifications)
                      for level in ('CONFIRMED', 'TENTATIVE', 'INSUFFICIENT', 'CONFLICT')} for choice in sorted(choices)}}
    return result


def status_group(raw_code, options):
    rule = options.status_mapping.get('statuses', {}).get(str(raw_code))
    return {'group': rule['group'], 'confidence': 'CONFIRMED' if rule.get('confirmed') else 'TENTATIVE'} if rule else {
        'group': 'UNKNOWN', 'confidence': 'INSUFFICIENT'}


def classification_cross(classifications):
    dimensions = tuple(DIMENSIONS)
    counts = Counter(tuple(row[name]['value'] for name in dimensions) +
                     (row['business_direction']['confidence'],) for row in classifications)
    return [dict(zip((*dimensions, 'business_confidence'), key), records=count)
            for key, count in sorted(counts.items())]
