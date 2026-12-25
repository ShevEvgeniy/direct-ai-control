# Восстановление Liberty

[Старт](START.md) · [Смена источников](PROVIDERS.md)

## Новый компьютер или новая организация

Команды PowerShell ниже рассчитаны на Git и Python 3.10–3.12. Используйте новый пустой рабочий каталог. Ветка передачи содержит исходное дерево main и материалы восстановления. Обычный клон загрузит также остальные доступные ветки. Не используйте shallow или single-branch.

~~~powershell
git clone --branch docs/liberty-handoff-20261225 https://github.com/ShevEvgeniy/direct-ai-control.git Liberty
Set-Location Liberty
git status --short --branch
git rev-parse HEAD
git fsck --full
python -B scripts/liberty_inventory.py --require-all
python -B -m packages.portability demo
python -B -m packages.portability demo --crm amocrm --tracking calltouch
~~~

Сравните HEAD с идентификатором переданного коммита. Для точного воспроизведения используйте отдельную рабочую копию на этом коммите. Если команда inventory возвращает 1, найдите tree_unavailable или count_changed. Проверьте полноту клона и наличие веток в исходном репозитории или резервной копии. Код 2 означает ошибку доступа или пути. tree_present проверяет дерево по его SHA и числу файлов. Полноту объектов дополнительно проверяет git fsck.

### Посмотреть Observer и панель рядом с основной версией

~~~powershell
$refs = Get-Content -Raw docs/handoff/refs.json | ConvertFrom-Json
$obs = $refs.'feature/acc-006-3-2-observer'.sha
$ui = $refs.'feature/ui-001-liberty-control-direct'.sha
git worktree add --detach ../Liberty-observer $obs
git worktree add --detach ../Liberty-ui $ui
git worktree list
git diff --stat $refs.main.sha $obs
~~~

Откройте ../Liberty-ui/apps/web/public/liberty-direct.html с учебным примером. Исходники наблюдателя находятся в ../Liberty-observer/packages/bridge. Команды не устанавливают и не запускают планировщик. Для разработки создайте свою ветку в чистой копии. Не переключайте ветку действующего наблюдателя.

### Автономные проверки

~~~powershell
python -m venv .venv
$py = (Resolve-Path .venv/Scripts/python.exe).Path
& $py -m pip install pytest==8.3.3 requests==2.32.3 tzdata
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
$env:PYTHONPATH = (Resolve-Path apps/worker).Path
& $py -B -m pytest -p no:cacheprovider -q tests apps/worker/tests
Push-Location ../Liberty-observer
$env:PYTHONPATH = (Resolve-Path apps/worker).Path
& $py -B -m pytest -p no:cacheprovider -q tests apps/worker/tests
Pop-Location
Remove-Item Env:PYTHONPATH
~~~

Установку выполнять в отдельной консоли. На Linux путь к Python в окружении — .venv/bin/python. Для запуска только новых тестов достаточно pytest и Git. Сравните результаты с [описью](INVENTORY.md). В Windows тест блокировки должен выполняться. Ошибки этого теста проверить до запуска наблюдения.

## Исходная Windows-машина

Работать в отдельной копии этой ветки. Введите корни прежнего основного Git и CJM. Указывайте каталоги, где находятся их .git. Команда показывает только состояние, количества и SHA. Она не выводит имена файлов, адреса кабинетов или значения конфигураций.

~~~powershell
$old = Read-Host 'Корень исходного direct-ai-control'
$cjm = Read-Host 'Корень CJM Workbench'
python -B scripts/liberty_inventory.py --repo "$old" --cjm "$cjm"
git -C "$old" worktree list
git -C "$old" branch --no-merged main
git -C "$cjm" branch --no-merged HEAD
Get-ScheduledTaskInfo -TaskName DirectAI-ACC006-Observer
~~~

Сопоставьте рабочие копии с прежней описью. Пропавший каталог, изменения в индексе, незакоммиченные файлы и stash требуют отдельной проверки на этой машине. Проверьте также локальные результаты незапланированных остановок, время последнего полного снимка, настройки ротации и зависимости Python. Отчёты с локальными путями оставляйте в защищённой среде.

### Закрытая резервная копия на исходной машине

Здесь две задачи. Для дальнейшего развития сохранить Git и локальные изменения. Для аварийного восстановления той же установки дополнительно сохранить состояние системы в защищённом контуре организации.

1. Подготовьте новое защищённое место вне деревьев Git. Выясните, у каких worktree единый каталог git-common-dir. Для связанных копий достаточно одного комплекта ссылок и объектов, для CJM нужен отдельный. История может содержать конфиденциальные данные.
2. Для **каждого самостоятельного** репозитория выполните команды ниже. Полный клон без заимствованных объектов предпочтителен. Если fsck сообщает об отсутствующих объектах или клон неполный, сначала устраните эту проблему. Для Git LFS и подмодулей проверьте наличие файлов и объектов отдельно.

~~~powershell
$source = Read-Host 'Корень одного репозитория'
$vault = Read-Host 'Новый защищённый каталог вне Git для этого репозитория'
if (Test-Path -LiteralPath $vault) { throw 'Нужен новый каталог' }
New-Item -ItemType Directory -Path $vault -ErrorAction Stop | Out-Null
$file = Join-Path $vault 'source.bundle'
$test = Join-Path $vault 'restore-test.git'
git -C "$source" fsck --full
if ($LASTEXITCODE) { throw 'Проверить целостность исходника' }
git -C "$source" bundle create "$file" --all HEAD
if ($LASTEXITCODE) { throw 'Копия не создана' }
git -C "$source" bundle verify "$file"
if ($LASTEXITCODE) { throw 'Ошибка проверки' }
git clone --mirror "$file" "$test"
if ($LASTEXITCODE) { throw 'Ошибка восстановления' }
git -C "$test" fsck --full
if ($LASTEXITCODE) { throw 'Восстановление неполно' }
$before = git -C "$source" for-each-ref --format="%(refname) %(objectname)" refs/heads refs/tags
$after = git -C "$test" for-each-ref --format="%(refname) %(objectname)" refs/heads refs/tags
Compare-Object $before $after
Get-FileHash -Algorithm SHA256 "$file"
~~~

3. Compare-Object должен вернуть пустой результат. Проверьте наличие каждого сохранённого HEAD рабочих копий через `git -C "$test" cat-file -t <SHA>` с подстановкой SHA. Ожидается commit. Особое внимание локальной ветке телефонии.
4. **Одного bundle недостаточно.** Он не сохраняет незакоммиченные изменения, игнорируемые файлы, состояния индексов, старые записи reflog и все прошлые stash. В согласованное время сделайте независимый закрытый снимок полного каталога .git, каждой связанной рабочей копии и CJM штатным средством резервирования. Убедитесь, что при восстановлении не осталось абсолютных ссылок на исходную машину. Сравните все ветки, HEAD, число stash, состояние индекса и выбранные файлы. Проверяйте копию в изоляции.
5. На прежней установке учтите частные настройки, защищённые ключи, справочники, журналы, файлы идентичности и использования пилота, checkpoints, последние успешные снимки и задание Windows. Базы сохраняйте согласованным снимком. Не публикуйте эти материалы и не переносите их в другую организацию. При утрате журнала нельзя считать, что отправок не было.
6. Контрольная копия считается готовой после запуска автономных тестов из восстановленного каталога. Не восстанавливайте активное расписание и права записи по умолчанию.

## Переезд без наследования кабинетов

Для другой организации достаточно открытого кода и новых настроек. Создайте отдельные каталоги проекта и журналов, новые ключи и профили доступа. Не копируйте старые .env, базы, идентификаторы, кабинеты, таблицы соответствий, историю клиентов и конверсий. Оставьте рабочий Bridge и его транспорт выключенными. Сначала проверьте [контракт выгрузок](PROVIDERS.md).
