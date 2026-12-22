"""Read-only product dimension. No CRM mapping or qualification authority here."""
import hashlib
import json
import re
from copy import deepcopy

from .config import outside_git

UNKNOWN = 'UNKNOWN'
PRODUCT_FIELDS = ('advertised_product', 'landing_product', 'requested_product',
                  'lead_product', 'deal_product', 'sold_product', 'product_confidence',
                  'product_mapping_version', 'product_consistency', 'product_source',
                  'lead_product_label', 'deal_product_label', 'requested_product_label',
                  'deal_products', 'product_notes')


class ProductMappingError(ValueError):
    pass


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProductMappingError('DUPLICATE_PRODUCT_MAPPING_KEY')
        result[key] = value
    return result


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


class ProductMapping:
    """Stable category IDs map each entity's own enum codes, never cross-ID equality."""
    def __init__(self, data):
        try:
            if (not isinstance(data, dict) or data.get('schema_version') != 1
                    or type(data.get('schema_version')) is not int
                    or not re.fullmatch('[A-Za-z0-9_.-]{1,64}', data['version'])
                    or not isinstance(data['categories'], dict) or not data['categories']):
                raise ValueError()
            for identity, label in data['categories'].items():
                if (not isinstance(identity, str) or identity == UNKNOWN
                        or not re.fullmatch('[A-Z][A-Z0-9_]{1,63}', identity)
                        or not isinstance(label, str) or not label.strip() or len(label) > 160):
                    raise ValueError()
            for entity in ('lead', 'deal'):
                config = data[entity]
                if (not re.fullmatch('UF_CRM_[A-Z0-9_]{1,64}', config['field'])
                        or not isinstance(config['options'], dict) or not config['options']):
                    raise ValueError()
                seen = set()
                for code, option in config['options'].items():
                    category = option['category']
                    if (not re.fullmatch('[1-9][0-9]{0,15}', code)
                            or category not in data['categories'] or category in seen
                            or option['label'] != data['categories'][category]):
                        raise ValueError()
                    seen.add(category)
                if seen != set(data['categories']):
                    raise ValueError()
            if data['lead']['field'] == data['deal']['field']:
                raise ValueError()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ProductMappingError('INVALID_PRODUCT_MAPPING') from None
        self._data = deepcopy(data)
        self.version = data['version'] + ':' + _digest(data)[:12]

    @classmethod
    def load(cls, path):
        try:
            path = outside_git(path)
            if path.stat().st_size > 256*1024:
                raise ValueError()
            return cls(json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_pairs))
        except ProductMappingError:
            raise
        except Exception:
            raise ProductMappingError('PRODUCT_MAPPING_UNAVAILABLE') from None

    def field(self, entity):
        return self._data[entity]['field']

    def label(self, category):
        return self._data['categories'].get(category, UNKNOWN)

    def schema(self, entity, fields):
        meta = fields.get(self.field(entity)) if isinstance(fields, dict) else None
        if not isinstance(meta, dict):
            return {}, 'FIELD_UNAVAILABLE'
        if meta.get('type') != 'enumeration' or meta.get('isMultiple') is not False:
            return {}, 'INCOMPATIBLE_FIELD_SCHEMA'
        options = meta.get('items')
        if not isinstance(options, list):
            return {}, 'INCOMPATIBLE_FIELD_SCHEMA'
        current = {}
        for item in options:
            if (not isinstance(item, dict) or not isinstance(item.get('VALUE'), str)
                    or not re.fullmatch('[1-9][0-9]{0,15}', str(item.get('ID', '')))
                    or str(item['ID']) in current):
                return {}, 'INCOMPATIBLE_FIELD_SCHEMA'
            current[str(item['ID'])] = item['VALUE']
        expected = {key: value['label'] for key, value in self._data[entity]['options'].items()}
        return current, 'MATCH' if current == expected else 'DICTIONARY_CHANGED'

    def resolve(self, entity, raw, fields):
        current, schema = self.schema(entity, fields)
        if schema == 'FIELD_UNAVAILABLE':
            return UNKNOWN, 'MISSING', schema
        if schema == 'INCOMPATIBLE_FIELD_SCHEMA':
            return UNKNOWN, 'UNMAPPED', schema
        if raw is None or raw is False or raw == '' or raw == [] or type(raw) is int and raw == 0 or raw == '0':
            return UNKNOWN, 'MISSING', schema
        # A multi-value payload is not a manager-selected dominant category.
        if type(raw) not in (str, int):
            return UNKNOWN, 'UNMAPPED', 'UNEXPECTED_PRODUCT_VALUE_TYPE'
        option = self._data[entity]['options'].get(str(raw))
        if option is None or current.get(str(raw)) != option['label']:
            return UNKNOWN, 'UNMAPPED', 'UNMAPPED_OR_CHANGED_OPTION'
        return option['category'], 'KNOWN', schema


def unknown_products(version='UNAVAILABLE', note='PRODUCT_DATA_UNAVAILABLE'):
    return dict(advertised_product=UNKNOWN, landing_product=UNKNOWN, requested_product=UNKNOWN,
                lead_product=UNKNOWN, deal_product=UNKNOWN, sold_product=UNKNOWN,
                product_confidence=UNKNOWN, product_mapping_version=version,
                product_consistency='UNKNOWN', product_source='NONE',
                lead_product_label=UNKNOWN, deal_product_label=UNKNOWN,
                requested_product_label=UNKNOWN, deal_products=[], product_notes=[note])


def classify(mapping, lead_value, deal_values, lead_fields, deal_fields):
    result = unknown_products(mapping.version)
    lead, lead_state, lead_schema = mapping.resolve('lead', lead_value, lead_fields)
    resolved = [mapping.resolve('deal', value, deal_fields) for value in deal_values]
    categories = sorted({category for category, state, _ in resolved if state == 'KNOWN'})
    result.update(lead_product=lead, lead_product_label=mapping.label(lead),
                  deal_product=categories[0] if len(categories) == 1 else UNKNOWN,
                  deal_product_label=mapping.label(categories[0]) if len(categories) == 1 else UNKNOWN,
                  deal_products=categories, product_notes=[])
    if lead_schema != 'MATCH' or any(schema != 'MATCH' for _, _, schema in resolved):
        result['product_notes'].append('PRODUCT_DICTIONARY_REVIEW')
    if len(deal_values) > 1:
        result['product_notes'].append('MULTIPLE_VISIBLE_DEALS')
    if lead_state == 'UNMAPPED' or any(state == 'UNMAPPED' for _, state, _ in resolved):
        result.update(product_consistency='UNMAPPED', product_confidence='LOW', product_source='REVIEW')
    elif len(categories) > 1 or lead != UNKNOWN and categories and lead != categories[0]:
        result.update(product_consistency='CONFLICT', product_confidence='LOW', product_source='REVIEW')
    elif len(deal_values) > 1 and any(state != 'KNOWN' for _, state, _ in resolved):
        result.update(product_consistency='UNKNOWN', product_confidence='LOW', product_source='REVIEW')
        result['product_notes'].append('INCOMPLETE_MULTI_DEAL_PRODUCTS')
    elif lead != UNKNOWN and categories:
        result.update(requested_product=lead, product_consistency='MATCH',
                      product_confidence='HIGH', product_source='LEAD_AND_DEAL')
    elif lead != UNKNOWN:
        result.update(requested_product=lead, product_consistency='LEAD_ONLY',
                      product_confidence='MEDIUM', product_source='LEAD')
    elif categories:
        result.update(requested_product=categories[0], product_consistency='DEAL_ONLY',
                      product_confidence='MEDIUM', product_source='DEAL')
    else:
        result.update(product_consistency='UNKNOWN', product_source='NONE')
    result['requested_product_label'] = mapping.label(result['requested_product'])
    # Existing inputs do not prove a clicked creative, landing product or sale.
    # In particular, campaign names and CRM stage/direction cannot fill them.
    return result


def observe_products(snapshot, crm, mapping):
    """Analytical reads only. Return sanitized records; never mutate snapshot/rules."""
    version = mapping.version if mapping is not None else 'UNAVAILABLE'
    if mapping is None:
        return {}, dict(status='NOT_CONFIGURED', version=version)
    eligible = {str(lead['ID']): lead for lead, group in snapshot.source
                if group['business_direction'].get('value') == 'MIKIZOL'
                and group['business_direction'].get('confidence') == 'CONFIRMED'}
    if not eligible:
        return {}, dict(status='NO_MIK_CASES', version=version)
    try:
        if snapshot.complete is not True or snapshot.coverage.get('links_complete') is not True:
            raise ValueError()
        # Opt in to exactly one additional read method on this in-memory client.
        if crm.client is not None:
            crm.client.allowed_methods |= frozenset(('crm.deal.fields',))
        lead_fields = crm.fields
        if not isinstance(lead_fields, dict):
            lead_fields = crm.reader.call('crm.lead.fields')['result']
        deal_fields = crm.reader.call('crm.deal.fields')['result']
        schemas = {entity: mapping.schema(entity, fields)[1] for entity, fields in (
            ('lead', lead_fields), ('deal', deal_fields))}
        # Never read an arbitrary field with the wrong schema as product data.
        lead_values, deals = {}, {}
        if schemas['lead'] not in ('FIELD_UNAVAILABLE', 'INCOMPATIBLE_FIELD_SCHEMA'):
            ids = sorted(eligible, key=int)
            for offset in range(0, len(ids), 50):
                batch = ids[offset:offset+50]
                rows = crm._read('product_lead_values', 'crm.lead.list', {
                    'filter': {'@ID': batch}, 'select': ['ID', 'DATE_MODIFY', mapping.field('lead')],
                    'order': {'ID': 'ASC'}}, len(batch))
                if {str(row.get('ID')) for row in rows} != set(batch):
                    raise ValueError()
                for row in rows:
                    original = eligible[str(row['ID'])]
                    if row.get('DATE_MODIFY') != original.get('DATE_MODIFY'):
                        raise ValueError()
                    lead_values[str(row['ID'])] = row.get(mapping.field('lead'))
        relevant = {}
        for lead_id in eligible:
            for deal in snapshot.links.get('lead:'+lead_id, ()):
                identity = str(deal['ID'])
                if identity in relevant:
                    raise ValueError()
                relevant[identity] = str(lead_id)
        if schemas['deal'] not in ('FIELD_UNAVAILABLE', 'INCOMPATIBLE_FIELD_SCHEMA'):
            ids = sorted(relevant, key=int)
            for offset in range(0, len(ids), 50):
                batch = ids[offset:offset+50]
                rows = crm._read('product_deal_values', 'crm.deal.list', {
                    'filter': {'@ID': batch}, 'select': ['ID', 'LEAD_ID', mapping.field('deal')],
                    'order': {'ID': 'ASC'}}, len(batch))
                if {str(row.get('ID')) for row in rows} != set(batch):
                    raise ValueError()
                for row in rows:
                    if str(row.get('LEAD_ID')) != relevant[str(row['ID'])]:
                        raise ValueError()
                    deals[str(row['ID'])] = row.get(mapping.field('deal'))
        records = {}
        for identity in eligible:
            key = 'lead:'+identity
            values = [deals.get(str(d['ID'])) for d in snapshot.links.get(key, ())]
            records[key] = classify(mapping, lead_values.get(identity), values, lead_fields, deal_fields)
        return records, dict(status='OBSERVED', version=version, schemas=schemas)
    except Exception:
        # Product data must not alter established Bridge decisions or availability.
        return {}, dict(status='PRODUCT_READ_INCOMPLETE', version=version)
