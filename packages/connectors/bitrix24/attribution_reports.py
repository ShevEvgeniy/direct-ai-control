"""Additional public projections only; no values, hashes, domains, staff or counter IDs."""
import json


def coverage_row(dimension, group, data):
    return {'dimension': dimension, 'group': group, 'records': data['records'],
            **{k + '_count': v for k, v in data['counts'].items()},
            **{k + '_percent': v for k, v in data['percent'].items()}}


def render_attribution(base, csv_text):
    data = base['attribution']
    identifiers = data['identifier_diagnostics']
    frequency = []
    for name, stats in identifiers['frequency'].items():
        frequency.extend({'identifier': name, 'row_type': 'BIN', **row} for row in stats['bins'])
        frequency.append({'identifier': name, 'row_type': 'SUMMARY', **{k: v for k, v in stats.items() if k != 'bins'}})
    daily = [coverage_row(row['dimension'], row['group'], row) for row in identifiers['daily_weekly']]
    daily.extend(coverage_row('modify_day', day, summary) for day, summary in identifiers['modification']['by_modify_day'].items())
    daily.extend({'dimension': 'modify_summary', 'metric': key, 'value': value}
                 for key, value in identifiers['modification'].items() if key != 'by_modify_day')
    cross = [coverage_row(row['dimension'], row['group'], row) for row in data['cross_analysis']]
    cross.extend(dict(dimension='classification_joint', **row) for row in data['classification_cross'])
    comparison = identifiers['comparison']
    if comparison.get('status') == 'CALCULATED':
        cross.extend(coverage_row('comparison', name, comparison[name]) for name in ('before', 'after'))
        cross.extend({'dimension': 'comparison_delta_pp', 'metric': key, 'value': value}
                     for key, value in comparison['delta_percentage_points'].items())
    def classification_rows(dimension):
        return [{'classification': value, 'confidence': level, 'records': count}
                for value, confidence in data['classification'][dimension]['joint'].items()
                for level, count in confidence.items()]
    qualified = data['qualified']
    qualified_rows = [{'metric': key, 'value': value} for key, value in qualified.items()
                      if not isinstance(value, (dict, list))]
    qualified_rows.extend({'metric': 'current_status_group', 'group': key, 'value': value}
                          for key, value in qualified['status_group_counts'].items())
    qualified_rows.extend({'metric': key, 'value': value} for key, value in qualified['current_linked_deals'].items())
    qualified_rows.extend(dict(metric='current_qualified_classification_joint', **row)
                          for row in qualified['current_classification_cross'])
    coverage = [coverage_row('qualified', 'CURRENT_CONVERTED', qualified['current_coverage'])]
    coverage.extend({'dimension': 'qualified_clientid_format', **row} for row in qualified['clientid_formats'])
    for dimension, summary in qualified['current_classifications'].items():
        coverage.extend({'dimension': dimension, 'group': group, 'records': count} for group, count in summary['counts'].items())
    delay = [{'metric': key, 'value': value} for key, value in qualified['confirmation_delay'].items()]
    delay.extend({'metric': key, 'value': qualified[key]} for key in
                 ('history_checked', 'history_unchecked', 'incomplete_checked_histories',
                  'first_achievements_with_complete_history', 'repeat_entries_observed', 'subsequent_exits_observed'))
    links = data['unresolved_links']
    link_rows = [{'scope': 'PERIOD_DEALS', 'state': state, 'deals': count,
                  'unique_lead_references': links['unique_references_by_state'][state]} for state, count in links['deals_by_state'].items()]
    link_rows.extend({'scope': 'CONTROL_UNIQUE_REFERENCES', 'state': state, 'unique_lead_references': count}
                     for state, count in links.get('control', {}).get('states', {}).items())
    report = '# Пригодность к дальнейшему сопоставлению\n\n'
    sections = [('Объём и полнота', {'run_id': base['run_id'], 'status': base['status'],
                 'period': base['period'], 'leads': identifiers['overall']['records'],
                 'pagination': base['pagination']}),
                ('Основные диагностические проблемы', {'data_quality': base['data_quality'],
                    'formats': [r for r in identifiers['formats'] if r['dimension'] == 'all'],
                    'unresolved_links': links}),
                ('Качество идентификаторов', identifiers['overall']),
                ('Направления, каналы, трафик и доставка', data['classification']),
                ('Кандидаты в качественные лиды', qualified),
                ('Динамика и сравнение', identifiers['comparison']),
                ('Потенциальное сопоставление в памяти', data['memory_matching_interface']),
                ('Непроверенные предположения', data['unverified_assumptions'])]
    for title, value in sections:
        report += f'## {title}\n\n```json\n' + json.dumps(value, ensure_ascii=False, indent=2) + '\n```\n\n'
    report += ('## Следующая проверка\n\nСогласовать частные mapping и назначение полей; проверить '
        'неразрешённые связи ограниченным list/get-контролем; затем отдельно исследовать историю и '
        'валидность идентификаторов через Метрику в ACC-003.6. CONVERTED — технический кандидат, '
        'не продажа и не подтверждённая рекламная конверсия. Интегральный процент готовности не рассчитывается.\n')
    return {'clientid-format-quality.csv': csv_text(identifiers['formats']),
        'clientid-frequency.csv': csv_text(frequency), 'clientid-daily.csv': csv_text(daily),
        'identifier-cross-analysis.csv': csv_text(cross), 'field-discovery.csv': csv_text(data['field_discovery']),
        'business-directions.csv': csv_text(classification_rows('business_direction')),
        'channel-classification.csv': csv_text(classification_rows('contact_channel')),
        'traffic-sources.csv': csv_text(classification_rows('traffic_source')),
        'delivery-systems.csv': csv_text(classification_rows('delivery_system')),
        'qualified-leads.csv': csv_text(qualified_rows), 'qualified-identifier-coverage.csv': csv_text(coverage),
        'qualification-delay.csv': csv_text(delay), 'unresolved-links.csv': csv_text(link_rows),
        'attribution-readiness.md': report}
