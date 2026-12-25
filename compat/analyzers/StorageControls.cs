using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;
using Microsoft.CodeAnalysis.Text;

// Characterize the seven original Storage analyzers, not the behavior of a running projection or store.
internal static class StorageControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.Storage";
    private const string Events = "using DigiTFactory.Libraries.SeedWorks.Events;\n";
    private const string Models = "using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;\n";
    private sealed record Rule(string Analyzer, string Title, string Message);
    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG301"] = new("StorageCommandDbAnalyzer", "Event Store — библиотечный",
            "Тип '{0}' — кастомный command DbContext; используй библиотечный EventStoreDbContext + AddEventStorePostgres (IAnemicModelRepository)"),
        ["QG302"] = new("StorageReadRepoAnalyzer", "Read Store — библиотечный",
            "Тип '{0}' — кастомный read-репозиторий; используй библиотечный AddReadStorePostgres + IReadModelStore/IReadRepository"),
        ["QG303"] = new("ReadModelMarkerAnalyzer", "Read-модель реализует IReadModel",
            "Тип '{0}' (имя *ReadModel) должен реализовать IReadModel<TBC>"),
        ["QG304"] = new("ProjectionHandlerAnalyzer", "Проекция — IDomainEventHandler",
            "Тип '{0}' (имя *EventHandler/*EventConsumer) должен реализовать IDomainEventHandler<TBC> (+ IObserver<IDomainEvent<TBC>>)"),
        ["QG305"] = new("ProjectionIdempotencyAnalyzer", "Проекция идемпотентна (Version)",
            "Проекция '{0}' должна проверять Version (existing.Version >= domainEvent.Version) перед Upsert — иначе повторное событие перезапишет read-модель"),
        ["QG306"] = new("ProjectionUpsertAnalyzer", "Проекция пишет через IReadModelStore.UpsertAsync",
            "Проекция '{0}' должна писать через IReadModelStore.UpsertAsync (читает IReadRepository.GetByIdAsync), а не в обход платформенного read-стора"),
        ["QG311"] = new("ValueObjectSerializationAnalyzer", "Сериализация VO не через фабрику",
            "Сериализуй Value Objects через ValueObjectSerializerFactory.Create + IValueObjectSerializer.Serialize, а не JsonSerializer.Serialize напрямую (QG-311): прямой вызов сериализует по интерфейсному типу и даёт {{}}"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/04-storage.md#qg-" + id[2..];
    private static string Format(string id) => Rules[id].Message + " | QG: " + Help(id);

    private static void CheckDescriptor(string id, DiagnosticDescriptor d)
    {
        var rule = Rules[id];
        if (d.Id != id || d.DefaultSeverity != DiagnosticSeverity.Error || !d.IsEnabledByDefault ||
            d.Category != "DigiTFactory" || d.Title.ToString() != rule.Title ||
            d.HelpLinkUri != Help(id) || d.MessageFormat.ToString() != Format(id) ||
            d.Description.ToString() != "" || d.CustomTags.Any())
            throw new InvalidOperationException($"Unexpected {rule.Analyzer} descriptor for {id}");
    }

    // Compile the actual marker, event and repository interfaces and their dependencies, outside the clients.
    private static MetadataReference Contracts(string source, MetadataReference core, CSharpCompilationOptions options)
    {
        string[] files = [
            "Definition/IBoundedContext.cs", "Definition/IBoundedContextDescription.cs",
            "Characteristics/ICommandSubject.cs", "Characteristics/ICommandToAggregate.cs", "Characteristics/IComplexKey.cs",
            "Characteristics/IHasKey.cs", "Characteristics/IHasVersion.cs", "Characteristics/IHasCorrelationToken.cs",
            "Result/DomainOperationResultEnum.cs", "Result/IDomainOperationResult.cs",
            "Events/IDomainEventHandler.cs", "Events/IDomainEvent.cs",
            "TacticalPatterns/IValueObject.cs", "TacticalPatterns/IReadModel.cs", "TacticalPatterns/Repository/IPaging.cs",
            "TacticalPatterns/Repository/IReadRepository.cs", "TacticalPatterns/Repository/IReadModelStore.cs",
        ];
        var trees = files.Select(file => CSharpSyntaxTree.ParseText(File.ReadAllText(Path.Combine(source, "Source", file)), path: file));
        var contexts = CSharpSyntaxTree.ParseText("""
            using DigiTFactory.Libraries.SeedWorks.Definition;
            public class Sales : IBoundedContext {}
            public class Inventory : IBoundedContext {}
            """, path: "Contexts.cs");
        var api = CSharpCompilation.Create("StoragePorts", trees.Append(contexts), [core], options);
        // The pinned contract files have unused using directives; the clients have no such exemption.
        var errors = api.GetDiagnostics().Where(d => d.Id != "CS8019").ToArray();
        if (errors.Length != 0) throw new InvalidOperationException(string.Join("\n", errors.AsEnumerable()));
        return api.ToMetadataReference();
    }

    private sealed record Hit(string Id, string Target, int Tree = 0)
    {
        public TextSpan Span(SyntaxTree tree)
        {
            var nodes = tree.GetRoot().DescendantNodes();
            return Id == "QG311"
                ? nodes.OfType<InvocationExpressionSyntax>().Single(i => i.ToString() == Target).Span
                : nodes.OfType<TypeDeclarationSyntax>().Single(t => t.Identifier.ValueText == Target).Identifier.Span;
        }

        // With no message arguments Roslyn returns the template verbatim, including QG311's doubled braces.
        public string Message => Id == "QG311" ? Format(Id) : string.Format(CultureInfo.InvariantCulture, Format(Id), Target);
    }

    public static async Task Verify(Assembly original, string source)
    {
        if (original.GetName().Name != AssemblyName ||
            original.GetTypes().Count(t => !t.IsAbstract && typeof(DiagnosticAnalyzer).IsAssignableFrom(t)) != Rules.Count)
            throw new InvalidOperationException($"Expected all seven analyzers from {AssemblyName}, got {original.FullName}");
        var analyzers = Rules.Select(pair =>
        {
            var (id, rule) = pair;
            var type = original.GetType($"{AssemblyName}.{rule.Analyzer}", throwOnError: true)!;
            var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
            CheckDescriptor(id, analyzer.SupportedDiagnostics.Single());
            return analyzer;
        }).ToImmutableArray();
        var options = new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary);
        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        MetadataReference[] references = [core, Contracts(source, core, options),
            MetadataReference.CreateFromFile(Assembly.Load("System.Runtime").Location),
            MetadataReference.CreateFromFile(typeof(System.Text.Json.JsonSerializer).Assembly.Location)];
        var names = new HashSet<string>();
        var counts = Rules.Keys.ToDictionary(id => id, _ => 0);
        int clean = 0;
        async Task Check(string name, string code, Hit[] expected, string path = "Storage.cs",
                         string? part = null, string partPath = "Part.cs")
        {
            if (!names.Add(name)) throw new InvalidOperationException($"Duplicate client {name}");
            var trees = new List<SyntaxTree> { CSharpSyntaxTree.ParseText(code, path: path) };
            if (part != null) trees.Add(CSharpSyntaxTree.ParseText(part, path: partPath));
            var compilation = CSharpCompilation.Create(name, trees, references, options);
            var hits = expected.Select(h => (h, span: h.Span(trees[h.Tree])))
                .OrderBy(x => x.h.Tree).ThenBy(x => x.span.Start).ThenBy(x => x.span.Length)
                .ThenBy(x => x.h.Id, StringComparer.Ordinal).ToArray();
            // Do not filter compiler diagnostics, analyzer exceptions, extra ids or duplicate locations.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => trees.IndexOf(d.Location.SourceTree!)).ThenBy(d => d.Location.SourceSpan.Start)
                .ThenBy(d => d.Location.SourceSpan.Length).ThenBy(d => d.Id, StringComparer.Ordinal).ToArray();
            if (actual.Length != hits.Length)
                throw new InvalidOperationException($"{name}: expected {hits.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            for (int i = 0; i < hits.Length; i++)
            {
                var (hit, span) = hits[i];
                var d = actual[i];
                var tree = trees[hit.Tree];
                if (d.Id != hit.Id || d.Severity != DiagnosticSeverity.Error || d.GetMessage() != hit.Message ||
                    d.Location.SourceTree != tree || d.Location.SourceSpan != span || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected {hit.Id} at {tree.FilePath}{span}: {hit.Message}, got {d}");
                CheckDescriptor(hit.Id, d.Descriptor);
                counts[d.Id]++;
            }
            if (actual.Length == 0) clean++;
        }

        Hit model = new("QG303", "OrderReadModel"), handler = new("QG304", "OrderEventHandler");
        Hit version = new("QG305", "OrderEventHandler"), upsert = new("QG306", "OrderEventHandler");
        const string projection = Models + Events + """
            using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
            record OrderReadModel(long Version) : IReadModel<Sales>;
            class OrderEventHandler : IDomainEventHandler<Sales>, System.IObserver<IDomainEvent<Sales>> {
                public void OnCompleted() {}
                public void OnError(System.Exception e) {}
                public void OnNext(IDomainEvent<Sales> e) {}
                async System.Threading.Tasks.Task Project(IDomainEvent<Sales> e,
                        IReadRepository<Sales, OrderReadModel> reader, IReadModelStore<Sales, OrderReadModel> writer) {
                    var existing = await reader.GetByIdAsync(e.Id);
                    if (existing != null && existing.Version >= e.Command.Version) return;
                    await writer.UpsertAsync(new OrderReadModel(e.Command.Version));
                }
            }
            """;
        await Check("OriginalPortsAndObserver", projection, []);
        await Check("ObserverOnly", projection.Replace("IDomainEventHandler<Sales>, ", ""), [handler]);
        await Check("HandlerContextMismatch", projection.Replace("IDomainEventHandler<Sales>", "IDomainEventHandler<Inventory>"), []);
        await Check("TwoHandlerContexts", projection.Replace("IDomainEventHandler<Sales>", "IDomainEventHandler<Sales>, IDomainEventHandler<Inventory>"), []);

        // QG303 requires a property on the symbol itself, not necessarily public, numeric, or on a top-level class.
        await Check("MissingMarker", "class OrderReadModel { public long Version { get; set; } }", [model]);
        await Check("PrivateStaticVersion", "abstract class OrderReadModel<T> { private static string Version => null; }", [model]);
        await Check("NestedVersion", "class Container { class OrderReadModel { int Version => 1; } class ChildReadModel {} }", [model]);
        await Check("PositionalRecord", @"record OrderReadM\u006fdel(long Version);", [model]);
        await Check("NoOwnVersion", """
            class OrderReadModel {}
            class FieldReadModel { public long Version = 1; }
            class MethodReadModel { public long Version() => 1; }
            class Base { public long Version => 1; }
            class DerivedReadModel : Base {}
            class LowerReadModel { int version => 1; }
            interface IVersion { long Version { get; } }
            class ExplicitReadModel : IVersion { long IVersion.Version => 1; }
            """, []);
        await Check("NotReadModelClasses", """
            struct OrderReadModel { public int Version => 1; }
            record struct OtherReadModel(long Version);
            interface IOrderReadModel { long Version { get; } }
            record OrderReadmodel(int Version); record ReadModelDto(int Version);
            """, []);
        await Check("ModelAlias", "using Marker = DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IReadModel<Sales>; record OrderReadModel(int Version) : Marker;", []);
        await Check("InheritedModelMarker", Models + """
            interface IView : IReadModel<Sales> {}
            class Base : IView {}
            class OrderReadModel : Base { long Version => 1; }
            record DirectReadModel(int Version) : IView;
            """, []);
        await Check("TwoModelContexts", Models + "record OrderReadModel(int Version) : IReadModel<Sales>, IReadModel<Inventory>;", []);
        await Check("ForeignModelNames", """
            namespace Other { interface IReadModel {} interface IReadModel<A,B> {} }
            record OrderReadModel(int Version) : Other.IReadModel;
            record ExtraReadModel(int Version) : Other.IReadModel<int,string>;
            """, []);
        await Check("AliasNotMarker", "using IReadModel = IView; interface IView {} record OrderReadModel(int Version) : IReadModel;", [model]);
        await Check("BaseNotInterface", "class IReadModel {} class OrderReadModel : IReadModel { long Version => 0; }", [model]);
        const string modelPart = "partial class OrderReadModel { public int Version => 1; }";
        await Check("ModelAcrossParts", Models + "partial class OrderReadModel : IReadModel<Sales> {}", [], part: modelPart);
        await Check("ModelFirstLocation", "partial class OrderReadModel {}", [model], part: modelPart);
        await Check("GeneratedProperty", "partial class OrderReadModel {}", [model], part: modelPart, partPath: "Version.g.cs");
        await Check("GeneratedFirstLocation", "partial class OrderReadModel {}", [], "Storage.g.cs", part: modelPart);

        // QG304 tests a resolved interface's simple name. QG305/306 inspect only class-declaration syntax.
        const string shape = " { void Apply(long Version, System.Action UpsertAsync) { if (Version > 0) UpsertAsync(); } }";
        await Check("HandlerWithoutObserver", Events + "class OrderEventHandler : IDomainEventHandler<Sales>" + shape, []);
        await Check("MissingHandlerMarker", "class OrderEventHandler" + shape, [handler]);
        await Check("RecordHandler", "record @OrderEventHandler;", [handler]);
        await Check("ConsumerAndNonClasses", """
            class OrderEventConsumer {} class OrderEventhandler {} class OrderEventHandlerBase {}
            interface IOrderEventHandler {} struct OrderEventHandler {} record struct ItemEventHandler;
            """, []);
        await Check("NestedGenericHandler", "class Outer { abstract class OrderEventHandler<T> {} }", [handler, version, upsert]);
        await Check("HandlerAlias", "using Marker = DigiTFactory.Libraries.SeedWorks.Events.IDomainEventHandler<Sales>; record OrderEventHandler : Marker;", []);
        await Check("IndirectHandler", Events + """
            interface IProject : IDomainEventHandler<Sales> {}
            record Projector : IProject;
            record OrderEventHandler : Projector;
            record OtherEventHandler : IProject;
            """, []);
        await Check("ForeignHandlerNames", """
            namespace Other { interface IDomainEventHandler {} interface IDomainEventHandler<A,B> {} }
            record OrderEventHandler : Other.IDomainEventHandler;
            record ExtraEventHandler : Other.IDomainEventHandler<int,string>;
            """, []);
        await Check("DeceptiveHandlerAlias", "using IDomainEventHandler = IProject; interface IProject {} record OrderEventHandler : IDomainEventHandler;", [handler]);
        // The lookalike base class is itself a target of all three handler rules.
        await Check("HandlerBaseNotInterface", "class IDomainEventHandler {} class OrderEventHandler : IDomainEventHandler" + shape,
            [new("QG304", "IDomainEventHandler"), new("QG305", "IDomainEventHandler"), new("QG306", "IDomainEventHandler"), handler]);
        const string partial = "partial class OrderEventHandler";
        await Check("PartialHandlerMarker", partial + shape, [version with { Tree = 1 }, upsert with { Tree = 1 }],
            part: Events + partial + " : IDomainEventHandler<Sales> {}");
        await Check("OneSymbolTwoDeclarations", partial + " {}", [handler, version, upsert, version with { Tree = 1 }, upsert with { Tree = 1 }],
            part: partial + " {}");

        Hit db = new("QG301", "CommandDbContext"), repo = new("QG302", "OrderReadRepository");
        Hit json = new("QG311", "JsonSerializer.Serialize(ValueObjects)");
        const string all = """
            using System.Text.Json;
            class @CommandDbContext {}
            record OrderReadRepository;
            record OrderReadModel(int Version);
            class OrderEventHandl\u0065r {
                string Save(object ValueObjects) => JsonSerializer.Serialize(ValueObjects);
            }
            """;
        Hit[] every = [db, repo, model, handler, version, upsert, json];
        await Check("AllRules", all, every);
        await Check("Client.Tests", all, every);
        await Check("LowercaseTests", all, every, "tests/Projection.cs");
        await Check("TestsPath", all, [db, repo, model, handler, version, upsert], "Client.Tests/Projection.cs");
        await Check("TestsSubstring", all, [db, repo, model, handler, version, upsert], "NotTestsAtAll.cs");
        await Check("GeneratedHeader", "// <auto-generated />\n" + all, []);
        await Check("GeneratedPath", all, [], "Projection.g.cs");

        // QG301 uses equality, QG302 uses a suffix. Neither inspects registrations or actual port usage.
        await Check("SimilarNames", """
            class OrderCommandDbContext {} class commandDbContext {} class CommandDbContextBase {}
            class OrderReadRepositoryBase {} class OrderReadrepository {} class EventStoreDbContext {}
            """, []);
        await Check("NonClassStores", "struct CommandDbContext {} record struct OrderReadRepository; interface IReadRepository {}", []);
        await Check("NestedStores", "class Container { record CommandDbContext<T>; abstract class OrderReadRepository<T> {} }", [db, repo]);
        await Check("BareSuffix", "class ReadRepository {} class IReadRepository {}", [new("QG302", "ReadRepository"), new("QG302", "IReadRepository")]);
        await Check("TwoStoreParts", "partial class CommandDbContext {} partial class OrderReadRepository {}", [db, repo],
            part: "partial class CommandDbContext {} partial class OrderReadRepository {}");
        await Check("SameStoreNames", "namespace A { class CommandDbContext {} class OrderReadRepository {} }",
            [db, repo, db with { Tree = 1 }, repo with { Tree = 1 }],
            part: "namespace B { class CommandDbContext {} class OrderReadRepository {} }");

        // QG305 needs '<', '<=', '>' or '>=' with the exact substring Version somewhere in the expression.
        static string Handler(string members) => Events + "class OrderEventHandler : IDomainEventHandler<Sales> { " + members + " }";
        static string Guard(string condition) => Handler($"void Run(long Version, System.Action UpsertAsync) {{ if ({condition}) UpsertAsync(); }}");
        await Check("NoChecks", Handler(""), [version, upsert]);
        await Check("Equality", Guard("Version == 1 || Version != 2"), [version]);
        await Check("RelationalPattern", Guard("Version is > 1"), [version]);
        await Check("UnrelatedComparison", Guard("1 < 2 && Version == 1"), [version]);
        await Check("LowercaseVersion", Guard("Version > 1").Replace("Version", "version"), [version]);
        await Check("GreaterThan", Guard("Version > 0"), []);
        await Check("GreaterOrEqual", Guard("Version >= 0"), []);
        await Check("LessThan", Guard("Version < 0"), []);
        await Check("LessOrEqual", Guard("Version <= 0"), []);
        await Check("CommentInsideComparison", Guard("1 /* Version */ < 2"), []);
        await Check("CheckAfterWrite", Handler("bool Run(int ApiVersion, System.Action UpsertAsync) { UpsertAsync(); return ApiVersion < 0; }"), []);
        await Check("NestedEvidence", Handler("class Inner { bool Check(int Version) => Version < 1; string Tag(int UpsertAsync) => nameof(UpsertAsync); }"), []);

        // QG306 accepts any IdentifierNameSyntax. No read, store receiver, invocation or await is required.
        const string compared = "bool Check(int Version) => Version >= 1; ";
        await Check("DeclarationOnly", Handler(compared + "void UpsertAsync() {}"), [upsert]);
        await Check("TextOnly", Handler(compared + "string Tag => \"UpsertAsync\"; /* UpsertAsync() */"), [upsert]);
        await Check("GenericCall", Handler(compared + "void UpsertAsync<T>() {} void Run() => UpsertAsync<int>();"), [upsert]);
        await Check("WrongCase", Handler(compared + "void Run(System.Action upsertAsync) => upsertAsync();"), [upsert]);
        await Check("EscapedIdentifier", Handler(compared + "int Get(int @UpsertAsync) => @UpsertAsync;"), []);
        await Check("NameofOnly", Handler(compared + "void UpsertAsync() {} string Tag => nameof(UpsertAsync);"), []);
        await Check("IndirectWrite", Handler(compared + "void Run(Writer w) => w.Write();") +
            "class Writer { void UpsertAsync() {} public void Write() => UpsertAsync(); }", [upsert]);
        await Check("PartsDoNotShareEvidence", Events + partial + " : IDomainEventHandler<Sales> { " + compared + " }",
            [upsert, version with { Tree = 1 }], part: partial + " { void Run(System.Action UpsertAsync) => UpsertAsync(); }");

        // QG311 examines only the written receiver and the text of the first argument, not value-object types.
        const string serializer = "using System.Text.Json;\n";
        const string serialize = "class Client { string Run(object ValueObjects) => JsonSerializer.Serialize(ValueObjects); }";
        await Check("RealEventValues", Events + serializer + """
            class Client {
                object GetValueObjects() => null;
                void Run(IDomainEvent<Sales> e, int ValueObjects) {
                    _ = JsonSerializer.Serialize(e.ChangedValueObjects);
                    _ = JsonSerializer.Serialize(GetValueObjects());
                    _ = JsonSerializer.Serialize<int>(ValueObjects);
                }
            }
            """, [new("QG311", "JsonSerializer.Serialize(e.ChangedValueObjects)"), new("QG311", "JsonSerializer.Serialize(GetValueObjects())"),
                  new("QG311", "JsonSerializer.Serialize<int>(ValueObjects)")]);
        await Check("RepeatedPayload", serializer + serialize, [json, json with { Tree = 1 }],
            part: serializer + serialize.Replace("Client", "Second"));
        await Check("NestedSerialization", serializer + serialize.Replace("(ValueObjects)", "(JsonSerializer.Serialize(ValueObjects))"),
            [new("QG311", "JsonSerializer.Serialize(JsonSerializer.Serialize(ValueObjects))"), json]);
        await Check("TextualPayload", serializer + """
            class Client {
                string Run(int NotValueObjectsAtAll) => JsonSerializer.Serialize(NotValueObjectsAtAll);
                string Tag() => JsonSerializer.Serialize("ValueObjects");
            }
            """, [new("QG311", "JsonSerializer.Serialize(NotValueObjectsAtAll)"), new("QG311", "JsonSerializer.Serialize(\"ValueObjects\")")]);
        await Check("ForeignSerializer", "static class JsonSerializer { public static string Serialize(object value) => null; }" + serialize, [json]);
        await Check("AliasReceiver", "using Json = System.Text.Json.JsonSerializer;\n" + serialize.Replace("JsonSerializer", "Json"), []);
        await Check("QualifiedReceiver", serialize.Replace("JsonSerializer", "System.Text.Json.JsonSerializer"), []);
        await Check("EscapedReceiver", serializer + serialize.Replace("JsonSerializer", "@JsonSerializer"), []);
        await Check("StaticImport", "using static System.Text.Json.JsonSerializer;\n" + serialize.Replace("JsonSerializer.", ""), []);
        await Check("PayloadCase", serializer + serialize.Replace("ValueObjects", "valueObjects"), []);
        await Check("OtherArgument", serializer + "class Client { string Run(JsonSerializerOptions ValueObjects) => JsonSerializer.Serialize(1, ValueObjects); }", []);
        await Check("NoArguments", "static class JsonSerializer { public static string Serialize() => null; } class Client { string Run() => JsonSerializer.Serialize(); }", []);

        int runs = names.Count, diagnostics = counts.Values.Sum();
        if (runs != 77 || clean != 36 || diagnostics != 92 || counts.Values.Any(n => n == 0))
            throw new InvalidOperationException($"Storage inventory changed: {runs} compilations, {clean} clean, {diagnostics} diagnostics: {string.Join(", ", counts)}");
        Console.WriteLine($"Storage source OK: {runs} Roslyn compilations ({clean} clean); {diagnostics} exact diagnostics: {string.Join(", ", counts)}");
    }
}
