"""Anonymized local reports. Source identifiers are never accepted by this writer."""
import csv
import json
from collections import Counter

FILES = ('01-preflight.json', '02-test-results.md', '03-code-review.md',
         '04-source-coverage.csv', '05-qualified-candidates.csv', '06-attribution-candidates.csv',
         '07-dry-run-decisions.csv', '08-rejection-reasons.csv', '09-deduplication-check.csv',
         '10-journal-summary.json', '11-hourly-simulation.csv', '12-data-quality.md',
         '13-final-report.md', '14-next-actions.md')


def write_csv(path, rows):
    rows = list(rows) or [{'status': 'NO_ROWS'}]
    columns = sorted({key for row in rows for key in row})
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        for row in rows:
            result = {}
            for key, value in row.items():
                if isinstance(value, (dict, list, tuple)):
                    value = json.dumps(value, ensure_ascii=False, sort_keys=True)
                if isinstance(value, str) and value.startswith(('=', '+', '-', '@')):
                    value = "'" + value
                result[key] = value
            writer.writerow(result)


def totals(rows):
    return {'event_rows': len(rows),
            'level1': sum(r['level1'] for r in rows),
            'level2': sum(r['level2'] for r in rows),
            'level3': sum(r['level3'] for r in rows),
            'main_preceding_clientid_matches': sum(
                r['level1'] and r['main_counter_preceding_match'] for r in rows),
            'time_filter_20d': sum(r['current_time_filter_20d'] for r in rows),
            'historical_technical_time_at_qualification': sum(
                r['historical_technical_time_at_qualification'] for r in rows),
            'control_21d_screen': sum(r['previous_control_21d_screen'] for r in rows),
            'blocked': sum(not r['level3'] for r in rows)}


REVIEW = """# Локальное ревью ACC-005

Исправлено:

- Payload fingerprint нормализован до точных Unix-секунд, независимо от записи часового пояса.
- Строгие типы JSON и счётчиков истории; UNKNOWN не заменяется true.
- При отзыве квалификации или изменении payload прежнее событие удерживается для разбора.
- Прерванное RESERVED становится UNKNOWN_DELIVERY без автоматического повтора.
- Checkpoint, решения, события и аудит сохраняются одной транзакцией.
- Журнал привязан к HMAC, порталу, счётчику и namespace; чужая БД запрещена.
- JSON stdin отклоняет дубли ключей, NaN, не-объекты и превышение лимитов до открытия SQLite.
- Лид и созданная из него сделка имеют общий canonical lead key; ClientID не ключ заявки.
- История и идентификаторы читаются только после подтверждения бизнес-направления.
- Несколько правдоподобных визитов не сворачиваются в последний.

Остаются бизнес-доказательства, дедупликация самостоятельных запросов между разными
лидами и проверка независимого отправителя. Сетевого upload-транспорта нет.
"""

QUALITY = """# Качество данных

CONVERTED — технический кандидат, а не автоматическое доказательство решения менеджера,
коммерческого смысла и уникальности запроса. Все пять бизнес-признаков без утверждённых
доказательств остаются UNKNOWN.

Совпадение ClientID и однозначный конкретный визит считаются отдельно. Несколько
правдоподобных визитов и контрольный счётчик требуют разбора. Последний визит не
выбирается автоматически.

Bridge требует менее 20 суток от выбранного визита. Прежний предварительный фильтр
21 дня рассчитывается отдельно. Историческая техническая пригодность оценивается на
момент первой квалификации, без изменения даты события.

Logs текущего дня недоступны. Два прохода используют один снимок в памяти.
Неполная пагинация и небезопасная история не допускаются до журналирования.
Потеря HMAC или повреждённая SQLite останавливают обработку без пересоздания ключа.
Локальный журнал не доказывает отсутствие передачи независимым отправителем.
"""

ACTIONS = """# Следующие задачи

1. Утвердить источники доказательств manager_confirmed, commercial, unique_request,
sender_exclusive и never_sent. Не выводить их из одного CONVERTED.
2. Проверить самостоятельность запросов между разными лидами. Canonical lead key
решает связь лид→сделка, но не все бизнес-дубли.
3. Установить действующего отправителя, цель и предыдущие передачи.
4. Разобрать несколько правдоподобных визитов; не выбирать последний без доказательств.
5. Учесть задержку Logs: перекрытие 48 часов и отдельная сверка предыдущих 21 суток.
6. ACC-005.2 — согласованный следующий этап допуска, повторяемости и контроля правил.
7. Фактические отправки, новая цель и расписание требуют отдельной задачи. Их здесь нет.
"""


def write_reports(output, e):
    h, live = e['historical'], e['live']
    ht, lt = totals(h), totals(live)
    preflight = {k: e[k] for k in ('run_id', 'now', 'settings', 'counters', 'local_exports',
                                  'visits_coverage', 'metrika_exports', 'http',
                                  'today_visits_available', 'scheduler_installed')}
    (output/FILES[0]).write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding='utf-8')
    (output/FILES[1]).write_text('# Автономные тесты\n\n' +
        json.dumps(e['test_results'], ensure_ascii=False, indent=2) +
        '\n\nHTTP и рабочие БД в unit-тестах запрещены. Mock-журнал изолирован.\n', encoding='utf-8')
    (output/FILES[2]).write_text(REVIEW, encoding='utf-8')
    coverage = [dict(scope=scope, **e[scope+'_source'], **totals(e[scope]),
                     excluded_before_history=e[scope+'_excluded']) for scope in ('historical', 'live')]
    coverage += [dict(scope='METRIKA', counter=counter, **data)
                 for counter, data in e['visits_coverage'].items()]
    write_csv(output/FILES[3], coverage)
    labeled = [dict(scope=scope, **row) for scope, rows in
               (('HISTORICAL', h), ('LIVE_DRY_RUN', live)) for row in rows]
    write_csv(output/FILES[4], labeled)
    write_csv(output/FILES[5], [row for row in labeled if row['level1']])
    write_csv(output/FILES[6], labeled)
    reasons = []
    for scope, rows in (('HISTORICAL', h), ('LIVE_DRY_RUN', live)):
        dimensions = {
            'PRIMARY': Counter(r['primary_decision'] for r in rows),
            'ALL_BLOCKERS': Counter(code for r in rows for code in r['reasons']),
            'BUSINESS_UNKNOWN': Counter('UNKNOWN_'+k.upper()
                                        for r in rows for k in r['unknown_business_rules'])}
        reasons += [dict(scope=scope, dimension=dimension, reason=reason, records=count)
                    for dimension, counts in dimensions.items() for reason, count in sorted(counts.items())]
    write_csv(output/FILES[7], reasons)
    replays = []
    hourly = []
    for scope in ('historical', 'live'):
        replay = e[scope+'_replay']
        for number, label in ((1, 'first'), (2, 'second')):
            result = replay[label]
            reservations = replay['first_new_reservations' if number == 1 else 'second_new_reservations']
            replays.append(dict(scope=scope, pass_number=number, new_reservations=reservations,
                                counts=result['counts'], rows=result['rows'], sent=result['sent']))
            if scope == 'live':
                hourly.append(dict(pass_number=number, **e['live_source'],
                                   checkpoint=replay['after']['checkpoint'],
                                   old_leads_new_qualification=sum(r['created_before_window']
                                       and r['qualification_in_window'] for r in live),
                                   new_reservations=reservations, sent=0, scheduler_installed=False))
    replays.append(dict(scope='MOCK', **e['mock']))
    write_csv(output/FILES[8], replays)
    journal = {'historical': e['historical_replay']['after'], 'live': e['live_replay']['after'],
               'same_snapshot_replayed': True, 'sent': 0,
               'privacy': 'HMAC keys and fingerprints only; no source identifiers or payloads'}
    (output/FILES[9]).write_text(json.dumps(journal, ensure_ascii=False, indent=2), encoding='utf-8')
    write_csv(output/FILES[10], hourly)
    quality = QUALITY
    if e.get('pilot'):
        quality = QUALITY.replace(
            'CONVERTED — технический кандидат, а не автоматическое доказательство решения менеджера,\n'
            'коммерческого смысла и уникальности запроса. Все пять бизнес-признаков без утверждённых\n'
            'доказательств остаются UNKNOWN.',
            'В режиме ACC-005.3 manager_confirmed, commercial и unique_request вычисляются\n'
            'по утверждённому регламенту, полной истории и видимым связям CRM.\n'
            'sender_exclusive и never_sent остаются UNKNOWN. Недоступная сделка не считается\n'
            'отсутствующей; бизнес-кандидат не равен доказанной рекламной конверсии.')
    (output/FILES[11]).write_text(quality, encoding='utf-8')
    sections = [
        ('A. Состояние Git', 'Работа в feature/acc-005-bridge после fast-forward. Итоговый SHA фиксируется после публикации проверенного кода.'),
        ('B. Ревью', REVIEW),
        ('C. Тесты', json.dumps(e['test_results'], ensure_ascii=False, indent=2)),
        ('D. Исправления', 'Нормализация времени, строгие типы, отзыв и изменение событий, атомарный checkpoint, аудит, изоляция и источники.'),
        ('E. Источники', 'Существующие Bitrix Client/Reader и scoped.prepare; существующий CJM-клиент и потоковые Logs. Директ и Roistat не требовались.\n\n'+json.dumps(e['http'])),
        ('F. Безопасность', 'DRY_RUN, UPLOAD_ENABLED=false, SENT=0. POST разрешён только для служебного visits-export. Цели, CRM, Директ и Roistat не изменялись.'),
        ('G. Историческая сверка', json.dumps(dict(source=e['historical_source'], results=ht),ensure_ascii=False,indent=2)+
         '\n\nСверка с предыдущим исследованием выполняется в частном отчёте. Строгий LEVEL 2 требует однозначного конкретного визита; совпадение ClientID считается отдельно.'),
        ('H. LEVEL 1', str(ht['level1'])+' исторических технических кандидатов. Бизнес-качество автоматически не доказано.'),
        ('I. LEVEL 2', str(ht['level2'])+' однозначных визитов; предшествующий main-counter ClientID найден у '+str(ht['main_preceding_clientid_matches'])+'. Несколько визитов не схлопывались в последний.'),
        ('J. LEVEL 3', str(ht['level3'])+' исторических и '+str(lt['level3'])+' из изменённых записей. UNKNOWN не заменялся true.'),
        ('K. Отклонения', '08-rejection-reasons.csv: основной исход, все блокеры и пять UNKNOWN-признаков. ALL_BLOCKERS не суммируется как число заявок.'),
        ('L. Повтор', 'Два прохода каждого снимка. Новых повторных резервирований: '+str(e['live_replay']['second_new_reservations'])+
         '. Отдельный mock: 1 SIMULATED, затем 1 ALREADY_SIMULATED.'),
        ('M. SQLite', json.dumps(journal,ensure_ascii=False,indent=2)),
        ('N. Часовой режим', 'Проверен DATE_MODIFY с перекрытием '+str(e['settings']['lookback_hours'])+
         ' часов, включая старые лиды. Решения и checkpoint транзакционны. Расписание выключено; сегодняшние визиты могут ожидать следующий Logs-проход.'),
        ('O. Реальные отправки', '0. Сетевой отправитель отсутствует.'),
        ('P. Блокеры ACC-005.2', 'Бизнес-доказательства, самостоятельность запроса, единственный отправитель, never_sent, неоднозначные визиты и актуальное окно.'),
        ('Q. PR', 'https://github.com/ShevEvgeniy/direct-ai-control/pull/7 — существующий PR. Автоматическое объединение не выполняется.')]
    if e.get('pilot'):
        from .qualification import summary
        overrides = {
            'A. Состояние Git': 'Диагностический запуск не выполняет Git-операций. Состояние ветки и публикации проверяется отдельно; частные данные вне Git.',
            'B. Ревью': 'Проверены изоляция журналов, строгие ручные заключения, полные видимые CRM-связи, отдельные пять признаков, получатели и рекламные доказательства. Невидимая сделка не подтверждается одной меткой BOTH.',
            'D. Исправления': 'Добавлена утверждённая квалификация и исследование контактных пар; старый режим сохранён. Подробные отчёты не заменяются краткой сводкой.',
            'H. LEVEL 1': str(ht['level1'])+' технических кандидатов. Бизнес-признаки по утверждённой политике:\n'+json.dumps(summary(h),ensure_ascii=False,indent=2),
            'N. Часовой режим': 'Фиксированные последние 48 часов, включая старые лиды. Два прохода одного снимка, новый изолированный checkpoint; рабочий журнал не используется.',
            'P. Блокеры ACC-005.2': 'ACC-005.3: sender_exclusive/never_sent, спорные связи и передача без доказанного происхождения, неоднозначные визиты и время. Готовность к ACC-006 не подтверждена.'}
        sections = [(title, overrides.get(title, text)) for title,text in sections]
    body = ('# ACC-005.3' if e.get('pilot') else '# ACC-005.1') + ' — итоговый отчёт\n\nRun: '+e['run_id']+'\n\nСтатус: PARTIAL.\n\n'
    body += '\n\n'.join('## '+title+'\n\n'+text for title,text in sections)
    answers = [
        'Технически пригодны: '+str(ht['level1'])+'. Бизнес-пригодность автоматически не доказана.',
        'Предшествующий main-counter ClientID: '+str(ht['main_preceding_clientid_matches'])+
        '; строгий однозначный LEVEL 2: '+str(ht['level2'])+'.',
        'Все пять бизнес-признаков требуют утверждённых источников доказательств.',
        'На изменённых реальных данных LEVEL 3: '+str(lt['level3'])+'. Это не прогноз потенциального объёма.',
        'Локальный повтор защищён HMAC и SQLite; независимый отправитель не исключён.',
        'К следующему этапу проектирования — да; к включению транспорта — нет до снятия блокеров.']
    if e.get('pilot'):
        answers[0] = 'Технически пригодны: '+str(ht['level1'])+'; допуск по всем пяти правилам: '+str(ht['level3'])+'.'
        answers[2] = 'Первые три признака вычисляются по утверждённой политике и фактам CRM; sender_exclusive и never_sent остаются UNKNOWN.'
    body += '\n\n## Ответы на обязательные вопросы\n\n'+'\n'.join(str(i)+'. '+text for i,text in enumerate(answers,1))
    body += '\n\n## Артефакты\n\n'+'\n'.join('- ['+name+']('+name+')' for name in FILES)
    if e.get('pilot'):
        body += ('\n\n## Утверждённая политика ACC-005.3\n\n'
                 'Решение менеджера определяется по утверждённому ручному регламенту и полной истории. '
                 'Коммерческий смысл подтверждается видимой связанной сделкой; самостоятельная новая '
                 'потребность — одной свежей отдельной сделкой при полной выборке видимых связей. '
                 'Это гарантия регламента, не независимое доказательство отсутствия ошибок CRM. '
                 'Контактные совпадения не объединяют повторные закупки. '
                 'sender_exclusive и never_sent остаются UNKNOWN. '
                 'При передаче вне подтверждённых направлений рекламное происхождение требует '
                 'отдельной проверки. Получатель выручки и сумма остаются UNKNOWN.\n\n'
                 'Сводка и пары: [15-qualification.json](15-qualification.json). '
                 'Историческая и изменённая выборки могут пересекаться; их количества не складываются.')
    (output/FILES[12]).write_text(body, encoding='utf-8')
    next_steps = ('# После ACC-005.3\n\nПроверить владельца выделенной цели и историю предыдущих отправок. '
        'Разобрать неподтверждённые связи/передачи и пять контактных пар, не объединять повторные закупки. '
        'Подготовить production-доставку и сверку UNKNOWN_DELIVERY по ACC-004. '
        'Реальная новая заявка в ACC-006 требует отдельного разрешения; здесь ничего не отправлять.') if e.get('pilot') else ACTIONS
    (output/FILES[13]).write_text(next_steps, encoding='utf-8')
