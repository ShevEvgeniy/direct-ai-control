"""Aggregate-only, immutable run directories. No legacy DB/report/config writes."""
import csv
import io
import json
from pathlib import Path
import uuid

from .config import ROOT
from .quality_identifiers import MATRIX

PREFIX = 'ACC-003.4'


def matrix_row(key, values):
    return {'group': key, 'records': values['records'],
            **{name + '_' + metric: values[name][metric]
               for name in MATRIX for metric in ('count', 'percent', 'unknown')}}


def csv_text(rows, columns=None):
    stream = io.StringIO(newline='')
    columns = columns or sorted({key for row in rows for key in row}) or ['status']
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: ("'" + str(value) if isinstance(value, str) and value.startswith(('=', '+', '-', '@')) else value)
                         for key, value in row.items()})
    return stream.getvalue()


def render(result):
    coverage = result.get('coverage', {})
    sources = [dict(matrix_row(key, values),
                    channel=result['limits']['source_mapping'].get(key, 'UNCLASSIFIED'),
                    unknown_in_dictionary=key in result.get('unknown_source_codes', []))
               for key, values in coverage.get('source', {}).items()]
    statuses = []
    for entity, entries in result.get('dictionaries', {}).items():
        for entry in entries:
            row = dict(entry, entity=entity)
            if entity == 'lead_statuses' and entry['code'] in coverage.get('status', {}):
                row.update(matrix_row(entry['code'], coverage['status'][entry['code']]))
            statuses.append(row)
    known_statuses = {row['code'] for row in result.get('dictionaries', {}).get('lead_statuses', [])}
    for key, values in coverage.get('status', {}).items():
        if key not in known_statuses:
            statuses.append(dict(matrix_row(key, values), code=key, entity='unknown_lead_status',
                                 name='Код ' + key, business_meaning='UNCONFIRMED'))
    weeks = {week['week']: week for week in result['period']['weeks']}
    weekly = [dict(matrix_row(key, values), **{k: v for k, v in weeks.get(key, {}).items() if k != 'week'})
              for key, values in coverage.get('week', {}).items()]
    links = [{'cohort': cohort, 'metric': key, 'value': value}
             for cohort, values in result.get('lead_deal_links', {}).items()
             for key, value in values.items() if not isinstance(value, dict)]
    quality = [dict(dataset=key, **value) for key, value in result.get('pagination', {}).items()]
    quality.extend({'dataset': 'aggregate', 'metric': key, 'value': value}
                   for key, value in result.get('data_quality', {}).items())
    report = '# ACC-003.4 — качество данных CRM\n\n'
    sections = [('Состояние запуска', {key: result[key] for key in ('run_id', 'timestamp', 'status')}),
                ('Период и границы', result['period']), ('Лимиты и оценка запросов', result['request_estimate']),
                ('Полнота загрузки', result.get('pagination', {})),
                ('Поля и справочники', {'field_counts': result.get('field_counts'),
                                       'dictionaries': result.get('dictionaries', {})}),
                ('Идентификаторы', result.get('identifiers', [])),
                ('Матрицы покрытия', coverage), ('Неизвестные источники', result.get('unknown_source_codes', [])),
                ('История статусов', result.get('history', {})),
                ('Связь лидов и сделок', result.get('lead_deal_links', {})),
                ('Признаки возможных дублей', result.get('duplicate_signals', {})),
                ('Ограничения', result['limitations'])]
    for title, data in sections:
        report += f'## {title}\n\n```json\n' + json.dumps(data, ensure_ascii=False, indent=2) + '\n```\n\n'
    files = {PREFIX + '-summary.json': json.dumps(result, ensure_ascii=False, indent=2),
            PREFIX + '-report.md': report,
            PREFIX + '-fields.csv': csv_text(result.get('fields', [])),
            PREFIX + '-sources.csv': csv_text(sources),
            PREFIX + '-statuses.csv': csv_text(statuses),
            PREFIX + '-identifiers.csv': csv_text(result.get('identifiers', [])),
            PREFIX + '-weekly.csv': csv_text(weekly),
            PREFIX + '-lead-deal-links.csv': csv_text(links),
            PREFIX + '-data-quality.csv': csv_text(quality)}
    if 'attribution' in result:
        from .attribution_reports import render_attribution
        files.update(render_attribution(result, csv_text))
    return files


def save_quality(result, root=ROOT):
    try:
        run_id = str(uuid.UUID(result['run_id']))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError('INVALID_RUN_ID') from None
    if run_id != result['run_id']:
        raise ValueError('INVALID_RUN_ID')
    files = render(result)
    root = Path(root)
    used = sum(p.stat().st_size for p in root.rglob('*') if p.is_file()) if root.exists() else 0
    if used + sum(len(value.encode('utf-8-sig')) for value in files.values()) > 100 * 1024 * 1024:
        raise RuntimeError('STORAGE_BUDGET_EXCEEDED')
    directory = root / 'reports' / PREFIX / run_id
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.mkdir(exist_ok=False)
    # Run directories are never replaced; a write failure leaves an explicitly incomplete directory.
    for name, value in files.items():
        with (directory / name).open('x', encoding='utf-8-sig' if name.endswith('.csv') else 'utf-8', newline='') as stream:
            stream.write(value)
    return directory
