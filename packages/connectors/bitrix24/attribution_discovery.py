"""Metadata hints only. Never select values merely because a field name matches."""
import re
from .quality_identifiers import code

PATTERNS = {
    'EMAIL_TRACKING': r'e[-_\s]?mail.*(?:track|тре[к]+инг)|заявка с почты|источник (?:обращения|заявки)',
    'ROISTAT_VISIT': r'roistat.*visit|визит.*roistat', 'ROISTAT_SOURCE': r'roistat.*source',
    'ROISTAT_MARKER': r'roistat.*marker', 'ROISTAT_PROJECT': r'roistat.*project',
    'CLIENT_ID': r'client.?id', 'YM_UID': r'ym.?uid|metrika', 'YCLID': r'yclid',
    'CALL_TRACKING': r'call.?track|колл.?тре[к]+инг', 'CALL_ID': r'call.?id|идентификатор звонка',
    'UIS': r'\buis\b', 'COMAGIC': r'comagic|co.?magic', 'FORM_ID': r'form.?id|форма сайта',
    'FORM_RESULT_ID': r'form.*result|результат.*форм', 'LANDING_PAGE': r'landing|посадочн',
    'PAGE_URL': r'page.?url|адрес страницы', 'REFERRER': r'referrer|referer',
    'BUSINESS_DIRECTION': r'business.*direction|направление', 'COMPANY_DIRECTION': r'company.*direction|компани',
    'DEPARTMENT': r'department|подразделени|отдел', 'PRODUCT_CATEGORY': r'product.*category|категори.*продук',
    'REQUEST_TYPE': r'request.*type|тип.*обращени',
    'TECHNICAL_NOTIFICATION': r'technical.*notification|техническ.*уведомлен|уведомлен.*атс',
}
DENIED_FIELDS = frozenset(('NAME', 'LAST_NAME', 'SECOND_NAME', 'FULL_NAME', 'EMAIL', 'PHONE',
                           'ADDRESS', 'COMMENTS', 'TITLE', 'SOURCE_DESCRIPTION'))


def discover_fields(fields, entity='lead'):
    rows = []
    for technical, metadata in fields.items():
        if code(technical, '') != technical or not isinstance(metadata, dict):
            continue
        labels = ' '.join(str(metadata.get(k, '')) for k in ('title', 'formLabel', 'listLabel', 'filterLabel'))
        kind = metadata.get('type')
        for role, pattern in PATTERNS.items():
            matched_code, matched_label = bool(re.search(pattern, technical, re.I)), bool(re.search(pattern, labels, re.I))
            if not matched_code and not matched_label:
                continue
            rows.append({'entity': entity, 'field': technical, 'safe_label': 'Поле ' + technical,
                         'type': kind if kind in ('string', 'integer', 'boolean', 'datetime', 'enumeration', 'crm_status', 'url') else 'UNKNOWN',
                         'multiple': metadata.get('isMultiple') if isinstance(metadata.get('isMultiple'), bool) else None,
                         'available': True, 'hypothesized_role': role,
                         'evidence': 'CODE_AND_LABEL' if matched_code and matched_label else 'CODE' if matched_code else 'LABEL',
                         'type_evidence': 'COMPATIBLE_STRING' if kind in ('string', 'url') else 'TYPE_REQUIRES_REVIEW',
                         'requires_confirmation': True, 'values_selected_automatically': False,
                         'sensitive_field_excluded': technical in DENIED_FIELDS})
    return rows
