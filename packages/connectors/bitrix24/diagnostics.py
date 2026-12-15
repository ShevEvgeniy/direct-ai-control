"""Aggregate-only diagnostics and local reports."""
import csv
import io
import json
import sqlite3
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from .client import ALLOWED, APIError, Client
from .config import ROOT, ConfigError, initialize, load_config
from .field_mapper import SPECIAL, groups, identifiers, present

def ratio(count, total):
    return {'count': count, 'percent': round(100 * count / total, 2) if total else None}

def analyze(rows, fields):
    candidates = groups(fields)
    counts, sources, stages, channels = Counter(), Counter(), Counter(), {}
    seen = set()
    for row in rows:
        lead_id = row.get('ID')
        if lead_id is not None:
            seen.add(str(lead_id))
        source = str(row.get('SOURCE_ID', 'UNKNOWN'))
        stage = str(row.get('STATUS_ID', 'UNKNOWN'))
        # Only dictionary keys are persisted by the caller.
        sources[source] += 1
        stages[stage] += 1
        flags = {group: any(present(row.get(key)) for key in keys)
                 for group, keys in candidates.items() if group != 'other'}
        flags['utm'] = any(present(row.get('UTM_' + key)) for key in
                           ('SOURCE', 'MEDIUM', 'CAMPAIGN', 'CONTENT', 'TERM'))
        found = identifiers(str(row.get('COMMENTS', '')) + '\n' + str(row.get('SOURCE_DESCRIPTION', '')))
        counts['ym_uid_main'] += flags['ym_uid']
        counts['ym_uid_comments_only'] += bool(found['ym_uid']) and not flags['ym_uid']
        counts['yclid_comments'] += bool(found['yclid'])
        counts['roistat_comments'] += bool(found['roistat'])
        conflict = False
        for name in found:
            main = {str(row[key]).strip() for key in candidates[name] if present(row.get(key))}
            conflict |= len(main | found[name]) > 1
        counts['conflicting_identifiers'] += conflict
        for name, value in flags.items():
            counts[name] += value
        technical = [flags[name] or bool(found[name]) for name in ('ym_uid', 'yclid', 'roistat')]
        counts['without_identifiers'] += not any(technical)
        counts['multiple_identifiers'] += sum(technical) > 1
        counts['potential_attribution'] += any(technical)
        bucket = channels.setdefault(source, Counter())
        bucket['leads'] += 1
        bucket['potential_attribution'] += any(technical)
    n = len(rows)
    catalog = []
    for key, meta in fields.items():
        observed = any(key in row for row in rows)
        item = {'id': key, 'name': str(meta.get('title', key)), 'type': meta.get('type'),
                'isRequired': meta.get('isRequired'), 'isMultiple': meta.get('isMultiple'),
                'isReadOnly': meta.get('isReadOnly'), 'isImmutable': meta.get('isImmutable'),
                'in_sample': observed,
                'filled_percent': (ratio(sum(present(row.get(key)) for row in rows), n)['percent']
                                   if observed else None),
                'potentially_writable': (meta.get('isReadOnly') is False and
                                         meta.get('isImmutable') is False),
                'write_permission': 'UNVERIFIED'}
        catalog.append(item)
    return {'sample_size': n, 'unique_ids': ratio(len(seen), n),
            'metrics': {key: ratio(value, n) for key, value in counts.items()},
            'sources': {key: ratio(value, n) for key, value in sources.items()},
            'stages': {key: ratio(value, n) for key, value in stages.items()},
            'channels': {key: {'leads': ratio(v['leads'], n),
                              'potential_attribution': ratio(v['potential_attribution'], v['leads'])}
                         for key, v in channels.items()},
            'fields': catalog, 'candidate_fields': candidates}

def collect(config, client=None):
    result = {'run_id': str(uuid.uuid4()), 'timestamp': datetime.now(timezone.utc).isoformat(),
              'status': 'WAITING_FOR_CREDENTIALS',
              'methods': {method: {'status': 'NOT_TESTED'} for method in sorted(ALLOWED)}, 'fields': [],
              'limitations': ['Права записи не проверялись. Значения идентификаторов не валидированы.',
                              'Названия полей дают кандидатов, их смысл требует подтверждения.',
                              'Комментарии timeline и история обращений не исследованы; проверяются COMMENTS и SOURCE_DESCRIPTION.',
                              'Бизнес-смысл стадий и соответствие каналам требуют согласования.']}
    if not config.webhook:
        return result
    if not config.enabled:
        result['status'] = 'DISABLED'
        return result
    client = client or Client(config)
    def probe(method, params=None, paged=False, result_key=None):
        try:
            value = list(client.pages(method, params, result_key)) if paged else client.call(method, params)['result']
            result['methods'][method] = {'status': 'AVAILABLE'}
            if paged:
                result['methods'][method].update(client.last_page)
            return value
        except APIError as exc:
            result['methods'][method] = {'status': 'ERROR', 'reason': str(exc)}
            return None
    for method in ('profile', 'scope'):
        probe(method)
    fields = probe('crm.lead.fields')
    fields = fields if isinstance(fields, dict) else {}
    deal_fields = probe('crm.deal.fields')
    statuses = probe('crm.status.list', paged=True) or []
    # Persist only explicit metadata columns, never entire remote objects.
    dictionaries = {entity: {str(row.get('STATUS_ID')): str(row.get('NAME', ''))
                             for row in statuses if row.get('ENTITY_ID') == entity}
                    for entity in ('STATUS', 'SOURCE')}
    result['dictionaries'] = dictionaries
    targets = ['Не обработан', 'Квалификация', 'Недозвон', 'Пропущенный',
               'Потенциальный ЛИД', 'Завершение обработки']
    result['requested_stages'] = {
        name: [code for code, label in dictionaries['STATUS'].items()
               if label.strip().casefold() == name.casefold()] for name in targets}
    since = (datetime.now(timezone.utc) - timedelta(days=config.lookback)).isoformat()
    select = set(SPECIAL) | {k for keys in groups(fields).values() for k in keys} | {'COMMENTS'}
    select = sorted(select & fields.keys()) if fields else ['ID', 'SOURCE_ID', 'STATUS_ID']
    rows = probe('crm.lead.list', {'filter': {'>=DATE_CREATE': since},
                                 'order': {'ID': 'ASC'}, 'select': select}, paged=True)
    if rows is not None:
        result.update(analyze(rows, fields))
        for section, entity in (('sources', 'SOURCE'), ('stages', 'STATUS'), ('channels', 'SOURCE')):
            safe = {}
            for key, value in result[section].items():
                safe_key = key if key in dictionaries[entity] else 'UNKNOWN'
                if safe_key not in safe:
                    safe[safe_key] = value
                elif section == 'channels':
                    for metric in ('leads', 'potential_attribution'):
                        safe[safe_key][metric]['count'] += value[metric]['count']
                else:
                    safe[safe_key]['count'] += value['count']
            for value in safe.values():
                if section == 'channels':
                    value['leads'] = ratio(value['leads']['count'], len(rows))
                    value['potential_attribution'] = ratio(value['potential_attribution']['count'], value['leads']['count'])
                else:
                    value.update(ratio(value['count'], len(rows)))
            result[section] = safe
        # Only exact dictionary labels are classified; ambiguous entries stay unclassified.
        labels = {'email': 'email', 'e-mail': 'email', 'электронная почта': 'email',
                  'звонок': 'звонки', 'звонки': 'звонки', 'форма сайта': 'формы сайта',
                  'формы сайта': 'формы сайта', 'мессенджер': 'мессенджеры',
                  'мессенджеры': 'мессенджеры', 'чат': 'чаты', 'чаты': 'чаты',
                  'прочее': 'прочие источники', 'прочие источники': 'прочие источники'}
        for code, channel in result['channels'].items():
            channel['dictionary_name'] = dictionaries['SOURCE'].get(code)
            channel['classification'] = labels.get(str(channel['dictionary_name']).strip().casefold(), 'UNCLASSIFIED')
        result['sample_scope'] = {'since': since, 'max_records': config.max_records,
                                  'denominator': 'полученная выборка доступных пользователю лидов',
                                  'api_total': result['methods']['crm.lead.list'].get('total'),
                                  'complete': result['methods']['crm.lead.list'].get('complete')}
    if rows:
        probe('crm.lead.get', {'id': rows[0]['ID']})
        history = probe('crm.stagehistory.list', {'entityTypeId': 1,
                        'filter': {'OWNER_ID': rows[0]['ID']}, 'order': {'ID': 'ASC'},
                        'select': ['ID', 'STAGE_ID', 'CREATED_TIME']}, True, 'items')
        result['history_sample_count'] = len(history) if history is not None else None
    else:
        for method in ('crm.lead.get', 'crm.stagehistory.list'):
            result['methods'][method] = {'status': 'NOT_TESTED', 'reason': 'NO_SAMPLE_LEAD'}
    deals = probe('crm.deal.list', {'filter': {'>=DATE_CREATE': since},
                                   'select': ['ID', 'LEAD_ID'], 'order': {'ID': 'ASC'}}, True)
    result['deal_link'] = {'metadata_has_lead_id': isinstance(deal_fields, dict) and 'LEAD_ID' in deal_fields,
                           'sample_with_lead_id': sum(present(r.get('LEAD_ID')) for r in deals) if deals is not None else None,
                           'first_qualification_date': 'UNVERIFIED: требуется согласовать стадию и исследовать полную историю'}
    result['status'] = 'COMPLETED' if all(
        v['status'] == 'AVAILABLE' and v.get('complete', True)
        for v in result['methods'].values()) else 'PARTIAL'
    result['lookback_days'] = config.lookback
    result['readiness'] = 'UNVERIFIED: покрытие — верхняя оценка; конверсии не отправлялись'
    return result

SECTIONS = [('Состояние подключения', 'status'), ('Доступность методов API', 'methods'),
            ('Структура полей', 'candidate_fields'), ('Потенциальная доступность записи', None),
            ('Статистика лидов', 'sample_size'), ('Заполненность идентификаторов', 'metrics'),
            ('Анализ источников', 'channels'), ('Анализ стадий', 'dictionaries'),
            ('Возможность связи со сделками', 'deal_link'),
            ('Потенциальная готовность к интеграции с Метрикой', 'readiness'),
            ('Обнаруженные ограничения', 'limitations'), ('Рекомендации по следующему этапу', None)]

def save(result, root=ROOT):
    initialize(root)
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    report = '# ACC-003.1 — диагностика Битрикс24\n'
    for index, (title, key) in enumerate(SECTIONS, 1):
        value = result.get(key, 'Не проверено') if key else (
            'Техническая изменяемость указана в CSV; права пользователя не подтверждены.' if index == 4 else
            'Внести вебхук локально, включить диагностику, согласовать поля, каналы и стадию квалификации; затем повторить аудит.')
        report += f'\n## {index}. {title}\n\n' + json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    output = io.StringIO(newline='')
    columns = ['id', 'name', 'type', 'isRequired', 'isMultiple', 'isReadOnly', 'isImmutable',
               'in_sample', 'filled_percent', 'potentially_writable', 'write_permission']
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for row in result['fields']:
        writer.writerow({k: ("'" + str(v) if isinstance(v, str) and v.startswith(('=', '+', '-', '@')) else v)
                         for k, v in row.items()})
    files = {'ACC-003.1-report.md': report, 'ACC-003.1-fields.csv': output.getvalue(),
             'ACC-003.1-summary.json': payload}
    used = sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
    budget = used + sum(len(v.encode('utf-8')) for v in files.values()) + len(payload.encode('utf-8')) * 2 + 65536
    if budget > 100 * 1024 * 1024:
        raise RuntimeError('STORAGE_BUDGET_EXCEEDED')
    with sqlite3.connect(root / 'database/diagnostics.db') as db:
        db.execute('CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, timestamp TEXT, status TEXT, summary TEXT)')
        db.execute('INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?)',
                   (result['run_id'], result['timestamp'], result['status'], payload))
    for name, content in files.items():
        path = root / 'reports' / name
        temporary = path.with_suffix(path.suffix + '.tmp')
        temporary.write_text(content, encoding='utf-8-sig' if name.endswith('.csv') else 'utf-8')
        temporary.replace(path)

def run(root=ROOT):
    initialize(root)
    try:
        result = collect(load_config(root / 'config/.env'))
    except ConfigError:
        result = collect(load_config(root / 'config/nonexistent', environ={}))
        result['status'] = 'INVALID_CONFIG'
    save(result, root)
    return result['status']
