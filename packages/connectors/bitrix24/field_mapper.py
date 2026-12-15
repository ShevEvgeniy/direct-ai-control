"""Metadata-driven candidates; candidate names do not confirm semantics."""
import re

SPECIAL = ('ID DATE_CREATE DATE_MODIFY STATUS_ID SOURCE_ID SOURCE_DESCRIPTION '
           'UTM_SOURCE UTM_MEDIUM UTM_CAMPAIGN UTM_CONTENT UTM_TERM TRACKING_SOURCE_ID '
           'UF_CRM_LEAD_YM_UID UF_CRM_1715167456186 UF_CRM_1733664620 UF_CRM_1690871410').split()
PATTERNS = {
    'ym_uid': r'ym.?uid|client.?id|metrika|метрик',
    'yclid': r'yclid', 'roistat': r'roistat',
    'campaign': r'campaign.?id|id.?campaign|рекламная кампания',
    'other': r'visit.?id|рекламный источник|сквозная аналитика|идентификатор визита|квалификац',
}

def present(value):
    if isinstance(value, (list, tuple)):
        return any(present(item) for item in value)
    return value is not None and value is not False and str(value).strip() not in ('', '0')

def groups(fields):
    result = {key: [] for key in PATTERNS}
    for key, metadata in fields.items():
        text = key + ' ' + ' '.join(str(metadata.get(k, '')) for k in
                                     ('title', 'formLabel', 'listLabel', 'filterLabel'))
        for group, pattern in PATTERNS.items():
            if re.search(pattern, text, re.I):
                result[group].append(key)
    return result

def identifiers(text):
    return {name: set(re.findall(pattern, text, re.I)) for name, pattern in {
        'ym_uid': r'(?:ym_uid|clientid)\s*[:=]\s*["\']?(\d{6,25})',
        'yclid': r'yclid\s*[:=]\s*["\']?(\d{6,30})',
        'roistat': r'roistat(?:_visit)?\s*[:=]\s*["\']?(\d{1,25})',
    }.items()}
