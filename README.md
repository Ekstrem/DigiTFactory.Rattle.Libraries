# DigiTFactory.Rattle.Libraries

Экспериментальный перенос [DigiTFactory.Libraries](https://github.com/Ekstrem/DigiTFactory.Libraries) на [Rattle](https://github.com/anthropics/rattle). Направление переноса и разрывы паритета — в [PORTING.md](PORTING.md). Не для production.

**[Матрица тестов и Quality Gates](parity/README.md)** содержит 152 случая .NET и 102 правила. CI сверяет исходную ревизию и наличие успешного результата каждого объявленного нативного теста. Это не означает, что весь исходный набор и анализаторы уже перенесены.

## SeedWorks

В `dtf_seedworks` контекст задаёт закрытый тип `V: ValueObject`, например enum со строго типизированными вариантами. Создай модель `Model<V>` и передай в `commit` исходную модель, кандидата, правила команды и правила состояния. Примеры — [тесты](seedworks/src/tests.rt).

```rattle
let next = old.candidate(command).with("n", Some(Field::Number(12)));
let result = commit(&old, &next, Rules::one(&can_change), Rules::one(&valid_state));
```

`Rules::skip()` явно пропускает стадию. Предикат возвращает `Check::Pass`, `Warn` или `Block`. Ошибки команды блокируют стадию состояния. При отказе `event()` возвращает `None`; диагностика доступна через `reasons()` и `changes()`. Если ошибок нет, событие содержит ID и версию исходной модели, команду кандидата с новой версией и дельту VO. Это не запись в БД. Версии передаются явно в Unix-мс, не вычисляются в домене.

## InMemory

`dtf_eventbus` реализует `EventBusProducer` для одного типа контекста. Вызов `publish_durable` синхронно дожидается всех обработчиков сохранения по порядку, затем вызывает проекции. `Err` прерывает сохранение и не запускает проекции. `Ok` содержит ошибки наблюдателей для диагностики. Это не общая транзакция: если поздний подписчик отказал, ранее завершившиеся записи не откатываются.

Как и в исходной библиотеке, пустой список подписчиков не является ошибкой шины: при подключении Event Store **обязательно** проверяй `has_durable()`. `publish` — только совместимость с наблюдателями, не путь записи команд. Подписчик `Both` при `publish_durable` получает только `save`. Отличия от .NET: вместо `Task` — синхронное завершение, вместо исключений обработчика — `Result`; `panic!` не перехватывается. См. [тесты доставки](eventbus/src/tests.rt).

## Проверочный стенд

`dtf_testing` — журнал и одна текущая строка проекции на ID **в памяти**, не драйвер БД. [Сквозной тест](testing/src/tests.rt) проводит изменение через `commit` → `InMemoryBus` → `Journal.append` → `View.apply`, читает историю на границе `42 → 50`, сравнивает все строки после чистого и повторного `rebuild`. Дополнительно проверяются отказ команды, конкурирующая запись, повтор, разрыв потока и восстановление после сбоя проекции.

Журнал требует начальную версию 0 и строго возрастающие отметки внутри ID. `at` включает указанную версию. `View` пропускает повторы и устаревшие дельты; если не хватает предшественника, возвращает `ProjectionGap`, а не применяет неполное состояние. Для чистого Rebuild создай новый `View` с тем же проектором. Тестовый журнал теряется при завершении процесса.

Для поведенческой части QG-707 используй `ProjectionCheck::Rebuild.verify` и `ProjectionCheck::Redelivery.verify`: две функции последовательно возвращают снимки через `Result`. Различие даёт `ProjectionFailure::Mismatch`, ошибка чтения — `ProjectionFailure::Capture`. `verify_by` принимает собственную функцию сравнения. Проверяй полное содержимое MV, а не только число строк. [Пример и отрицательные контроли](testing/src/tests.rt) не подменяют проверки реального сервиса.

## Эталон сериализации .NET

`compat/dotnet` — только тестовый инструмент: он использует опубликованный [SeedWorks 1.0.0](https://www.nuget.org/packages/DigiTFactory.Libraries.SeedWorks/1.0.0) через `netstandard2.1` на .NET 8. Это не зависимость библиотеки Rattle. Генератор, в отличие от пробника сигнатур, вызывает реальный сериализатор и проверяет восстановленные типы и значения. [Эталоны](compat/dotnet-vectors.json) покрывают пустой словарь, три разных VO и Unicode с отрицательным числом и `false` для JSON-envelope, MessagePack и Protobuf.

```sh
dotnet build -c Release compat/dotnet/Reference.csproj
dotnet compat/dotnet/bin/Release/net8.0/Reference.dll
dotnet compat/dotnet/bin/Release/net8.0/Reference.dll compat/dotnet-vectors.json
```

Без аргументов программа выводит словарь эталонов. С путём к такому словарю проверяет семантику каждой записи через .NET, независимо от порядка ключей. Для обратной проверки нужно передать результат **кодека Rattle**, а не эталонный файл. Пока этот шаг не выполнен, проверен только источник формата.

## Сборка

Нужны Linux x86-64 с AVX2, Bazelisk как `bazel` и соседняя копия upstream `../rattle` на `3237c1496bb7566637d2bacf51c67d8c984d4e56`. Собери компилятор [по инструкции upstream](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source). Ожидаемый путь: `../rattle/rattle/build/rattle`. Из корня этой библиотеки:

```sh
bazel build --output_groups=code //seedworks:dtf_seedworks //eventbus:dtf_eventbus //testing:dtf_testing
bazel test --test_output=all //seedworks:seedworks_test //eventbus:eventbus_test //testing:testing_test
```

Обе команды **без доказательств**. Тесты запускай в одноразовой изолированной среде. Для отдельной попытки проверки доказательств библиотеки убери `--output_groups=code`. Стандартная проверка безопасности сама по себе не доказывает бизнес-правила.

[Actions](.github/workflows/rattle.yml) запускается только при push в `main` и вручную. Вместо многочасового bootstrap на одноразовый runner загружается [неофициальный бинарник](https://github.com/mquan1192/rattle-toolchain/releases/tag/rattle-3237c1496), с проверкой SHA-256 по [независимой сборке](https://github.com/oh-meh/rattle-unofficial-build#release-3237c14-1). Это допущение о доверии, не подпись разработчиков Rattle. Исходники стандартной библиотеки берутся из закреплённого upstream. Режим `proofs` — отдельная экспериментальная проверка.
