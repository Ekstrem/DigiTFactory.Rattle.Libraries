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

## Сериализация VO и совместимость с .NET

В адаптере хранения подключи [dtf_serialization](serialization/src/lib.rt). Реализуй `Codec` для закрытого набора VO контекста и задай взаимно однозначный `Registry` стабильных алиасов. `Serializer::create_default(codec, registry)` пишет JSON-массив `{key,type,payload}`. `Serializer::new` также принимает `Format::Protobuf` или `Format::MessagePack` (бинарная версия 1, наружу Base64). Форму **самого payload** задаёт контекст. Не путай этот контракт с сообщением внешнего брокера или «голым» словарём VO.

[ScalarCodec](serialization/src/scalar.rt) реализует три тестовых типа `str`, `int` (Int32), `bool`, не произвольные классы .NET. Пример [использования](serialization/src/tests.rt). Ключи и алиасы чувствительны к регистру. Для очистки через `None` нужен отдельный контракт: сериализатор отклоняет её, а не теряет изменение. Более строгие требования, чем у источника: только зарегистрированные типы без поиска сборок, без повторных ключей, некорректных/неполных записей, неизвестных версий, null и пустого объекта вместо VO. Для JSON пределы 8 МиБ UTF-8, 64 контейнера в глубину, 65 536 значений; для бинарных конвертов 4 МиБ до Base64. Порядок полей и запись Unicode могут отличаться от .NET.

`compat/dotnet` — только тестовый инструмент: он использует опубликованный [SeedWorks 1.0.0](https://www.nuget.org/packages/DigiTFactory.Libraries.SeedWorks/1.0.0) через `netstandard2.1` на .NET 8. Это не зависимость библиотеки Rattle. [Эталоны](compat/dotnet-vectors.json) — четыре случая × три формата: пустой словарь, разнотипные VO, Unicode с отрицательным числом и `false`, границы Int32 с нулём, пустой и длинной строками и ключами разного регистра.

```sh
dotnet build -c Release compat/dotnet/Reference.csproj
dotnet compat/dotnet/bin/Release/net8.0/Reference.dll
dotnet compat/dotnet/bin/Release/net8.0/Reference.dll compat/dotnet-vectors.json
bazel build //compat/rattle:vectors
python3 compat/interop.py compat/dotnet/bin/Release/net8.0/Reference.dll bazel-bin/compat/rattle/vectors
```

Последняя команда вызывает обе программы: [Rattle](compat/rattle/src/main.rt) читает свежий вывод .NET и проверяет каждый конкретный тип и значение, затем самостоятельно сериализует заново построенные словари. [.NET](compat/dotnet/Program.cs) читает результат и сверяет семантику. Шесть отрицательных контролей подставляют корректный конверт с неверными значениями и требуют отказа **с указанием подменённого случая** в обоих направлениях.

## Сборка

Нужны Linux x86-64 с AVX2, Bazelisk как `bazel` и соседняя копия upstream `../rattle` на `3237c1496bb7566637d2bacf51c67d8c984d4e56`. Собери компилятор [по инструкции upstream](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source). Ожидаемый путь: `../rattle/rattle/build/rattle`. Из корня этой библиотеки:

```sh
bazel build --output_groups=code //seedworks:dtf_seedworks //eventbus:dtf_eventbus //testing:dtf_testing //serialization:dtf_serialization
bazel test --test_output=all //seedworks:seedworks_test //eventbus:eventbus_test //testing:testing_test //serialization:serialization_test
```

Обе команды **без доказательств**. Тесты запускай в одноразовой изолированной среде. Для отдельной попытки проверки доказательств библиотеки убери `--output_groups=code`. Стандартная проверка безопасности сама по себе не доказывает бизнес-правила.

Отдельно запусти `python3 parity/contracts.py bazel`. Это клиенты настоящих библиотек, а не копии их сигнатур. Сначала собирается [допустимый код](parity/compile/src/accepted.rt). Каждый отрицательный пример — отдельная цель `manual`, исключённая из обычной сборки. [Проверка](parity/contracts.py) требует отказа компилятора с ожидаемой причиной на строке `// reject`; сбой Bazel, ошибка другой строки и принятие неправильного кода не проходят. Охват ограничен: проверяется арность `commit`, закрытость решения, передача `Option` вместо события и прямая передача дельты в JSON. Эти проверки не выявляют все обходные пути в произвольном коде.

[Actions](.github/workflows/rattle.yml) запускается только при push в `main` и вручную. Вместо многочасового bootstrap на одноразовый runner загружается [неофициальный бинарник](https://github.com/mquan1192/rattle-toolchain/releases/tag/rattle-3237c1496), с проверкой SHA-256 по [независимой сборке](https://github.com/oh-meh/rattle-unofficial-build#release-3237c14-1). Это допущение о доверии, не подпись разработчиков Rattle. Исходники стандартной библиотеки берутся из закреплённого upstream. Режим `proofs` — отдельная экспериментальная проверка.
