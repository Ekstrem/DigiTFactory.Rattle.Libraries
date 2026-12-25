using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;
using Microsoft.CodeAnalysis.Text;

// Measure the original Application analyzers, including false positives and omissions.
// A clean compilation here is not a claim that the client implements CQRS or verifies a JWT.
internal static class ApplicationControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.Application";
    private const string Tactical = "DigiTFactory.Libraries.SeedWorks.TacticalPatterns";
    private const string Markers = "using " + Tactical + ";\n";
    private sealed record Rule(string Analyzer, string Title, string Message,
                               DiagnosticSeverity Severity = DiagnosticSeverity.Error);

    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG201"] = new("CommandInterfaceAnalyzer", "Команда/запрос реализует IRequest",
            "Тип '{0}' (имя *Command/*Query) должен реализовать MediatR IRequest<TResult>"),
        ["QG202"] = new("HandlerProviderAnalyzer", "Обработчик использует провайдер",
            "Обработчик '{0}' вызывает Aggregate.CreateInstance напрямую — используй AggregateProvider (декорирует агрегат Notifier'ом, QG-101)"),
        ["QG203"] = new("HandlerNoDomainLogicAnalyzer", "Обработчик без доменной логики",
            "Обработчик '{0}' содержит доменную валидацию (*Validator) — валидация/переходы только в агрегате (IBusinessOperationValidator/Assertion)"),
        ["QG204"] = new("QueryHandlerReadRepoAnalyzer", "IQueryHandler читает только Read-репозиторий",
            "IQueryHandler '{0}' должен читать через IReadRepository/IQueryableReadRepository, а не кастомный I{Context}QueryRepository/Event Store"),
        ["QG206"] = new("RequestDtoFlatAnalyzer", "Request DTO плоский",
            "Тип '{0}' (имя *Command/*Query) не должен реализовать IValueObject — Request DTO плоский, без доменных VO",
            DiagnosticSeverity.Warning),
        ["QG209"] = new("ActorFromAuthAnalyzer", "Владелец — из JWT sub, не из тела команды",
            "Команда '{0}' не должна нести ClientId — владелец/actor берётся из авторизации (JWT sub)"),
        ["QG210"] = new("CommandHandlerProviderAnalyzer", "CommandHandler инжектит IAggregateProvider",
            "CommandHandler '{0}' должен инжектить IAggregateProvider в конструктор (или пометить [CommandHandlerNoAggregate])"),
        ["QG210W"] = new("CommandHandlerProviderAnalyzer", "CommandHandler без агрегата",
            "CommandHandler '{0}' помечен [CommandHandlerNoAggregate] — без IAggregateProvider (осознанное исключение)",
            DiagnosticSeverity.Warning),
        ["QG211"] = new("AggregateProviderScopingAnalyzer", "IAggregateProvider — только в ICommandHandler",
            "Тип '{0}' инжектит IAggregateProvider, но не реализует ICommandHandler — провайдер агрегата доступен только командным хендлерам"),
        ["QG212"] = new("QueryRepositoryScopingAnalyzer", "IQueryRepository — только в IQueryHandler",
            "Тип '{0}' инжектит IQueryRepository/IReadRepository, но не реализует IQueryHandler — query-репозиторий доступен только запросным хендлерам"),
        ["QG213"] = new("HandlerModelBuildingAnalyzer", "Handler собирает доменную модель",
            "Handler не должен создавать AnemicModel/Root/State или вызывать доменный builder; новое состояние создаёт бизнес-метод агрегата (QG-213)"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/03-application.md#qg-" + id[2..5];
    private static string Format(string id) => Rules[id].Message + " | QG: " + Help(id);

    private static void CheckDescriptor(string id, DiagnosticDescriptor d)
    {
        var rule = Rules[id];
        if (d.Id != id || d.DefaultSeverity != rule.Severity || !d.IsEnabledByDefault ||
            d.Category != "DigiTFactory" || d.Title.ToString() != rule.Title ||
            d.HelpLinkUri != Help(id) || d.MessageFormat.ToString() != Format(id) ||
            d.Description.ToString() != "" || d.CustomTags.Any())
            throw new InvalidOperationException($"Unexpected {rule.Analyzer} descriptor for {id}");
    }

    // Both handler markers and the actual Attribute declaration come from the pinned checkout.
    private static SyntaxTree Original(string file)
    {
        using var resource = typeof(ApplicationControls).Assembly.GetManifestResourceStream(file)
            ?? throw new InvalidOperationException($"Missing original TacticalPatterns/{file}");
        using var reader = new StreamReader(resource);
        return CSharpSyntaxTree.ParseText(reader.ReadToEnd(), path: file);
    }

    // The remaining names and relationships are compile-only probes, not a second SeedWorks.
    private const string Contracts = """
        namespace MediatR { public interface IRequest<T> {} }
        public interface IRequestFactory {}
        public interface IIndirectRequest : MediatR.IRequest<int> {}
        public interface IValueObject {}
        public interface IValue : IValueObject {}
        public class Amount : IValueObject {}
        public class ActorDto { public int ClientId => 1; }
        public interface IAggregateProvider<T,U> {}
        public interface IAggregateProviderWithCompletion<T,U> : IAggregateProvider<T,U> {}
        public interface IAnemicModelRepository<T,U> {}
        public interface IEventStoreRepository {}
        public interface IQueryRepository<T,U> {}
        public interface IReadRepository<T,U> {}
        public interface IQueryableReadRepository<T,U> : IReadRepository<T,U> {}
        public interface IAccountQueryRepository {}
        public interface IHistory : IEventStoreRepository {}
        public class Aggregate { public static void CreateInstance() {} }
        public class Aggregate<T> { public static void CreateInstance(object model, object scope) {} }
        public class AmountValidator {}
        public class AmountValidator<T> {}
        public class AmountAssertion {}
        public class AccountAnemicModel { public static void Create() {} }
        public class AccountAggregateRoot { public static void CreateInstance() {} }
        public class AccountState {}
        public class AccountRoot<T> {}
        public class Options {
            public void WithRoot() {} public void WithState() {} public void Build() {}
        }
        namespace Other {
            public class TreeRoot {}
            public interface ICommandHandler {}
            public interface IQueryHandler {}
            public class IAggregateProvider {}
            public class IQueryRepository {}
            public interface IValueObject {}
            public class CommandHandlerNoAggregate : System.Attribute {}
        }
        """;

    // Type diagnostics point to identifiers. QG213 points to the entire expression, potentially twice.
    private sealed record Hit(string Id, string Target, int Tree = 0)
    {
        public TextSpan Span(SyntaxTree tree)
        {
            var nodes = tree.GetRoot().DescendantNodes();
            return Id == "QG213"
                ? nodes.Single(n => (n is InvocationExpressionSyntax or ObjectCreationExpressionSyntax) &&
                                    n.ToString() == Target).Span
                : nodes.OfType<TypeDeclarationSyntax>().Single(t => t.Identifier.ValueText == Target).Identifier.Span;
        }

        // The unescaped {Context} in QG204 makes Roslyn return the raw template, including {0}.
        public string Message => Id == "QG204" ? Format(Id) : string.Format(CultureInfo.InvariantCulture, Format(Id), Target);
    }

    public static async Task Verify(Assembly original)
    {
        if (original.GetName().Name != AssemblyName)
            throw new InvalidOperationException($"Expected {AssemblyName}, got {original.FullName}");
        var analyzers = Rules.GroupBy(pair => pair.Value.Analyzer).Select(group =>
        {
            var type = original.GetType($"{AssemblyName}.{group.Key}", throwOnError: true)!;
            var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
            var descriptors = analyzer.SupportedDiagnostics.ToDictionary(d => d.Id);
            if (descriptors.Count != group.Count())
                throw new InvalidOperationException($"Unexpected descriptors in {group.Key}");
            foreach (var (id, _) in group) CheckDescriptor(id, descriptors[id]);
            return analyzer;
        }).ToImmutableArray();
        if (analyzers.Length != 10 || original.GetTypes().Count(t => !t.IsAbstract && typeof(DiagnosticAnalyzer).IsAssignableFrom(t)) != 10)
            throw new InvalidOperationException("Expected all ten original Application analyzers");

        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        var options = new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary);
        var api = CSharpCompilation.Create("ApplicationPorts", [Original("ICommandHandler.cs"), Original("IQueryHandler.cs"),
            Original("CommandHandlerNoAggregateAttribute.cs"), CSharpSyntaxTree.ParseText(Contracts)], [core], options);
        if (!api.GetDiagnostics().IsEmpty)
            throw new InvalidOperationException(string.Join("\n", api.GetDiagnostics()));
        var ports = api.ToMetadataReference();
        var names = new HashSet<string>();
        var counts = Rules.Keys.ToDictionary(id => id, _ => 0);
        int clean = 0;
        async Task Check(string name, string source, Hit[] expected, string path = "Application.cs",
                         string? part = null, string partPath = "Part.cs", bool checkAttribute = false)
        {
            if (!names.Add(name)) throw new InvalidOperationException($"Duplicate client {name}");
            var trees = new List<SyntaxTree> { CSharpSyntaxTree.ParseText(source, path: path) };
            if (part != null) trees.Add(CSharpSyntaxTree.ParseText(part, path: partPath));
            var compilation = CSharpCompilation.Create(name, trees, [core, ports], options);
            if (checkAttribute)
            {
                var target = compilation.GetTypeByMetadataName("Write")!;
                var marker = compilation.GetTypeByMetadataName(Tactical + ".CommandHandlerNoAggregateAttribute");
                if (marker == null || !SymbolEqualityComparer.Default.Equals(target.GetAttributes().Single().AttributeClass, marker))
                    throw new InvalidOperationException($"{name}: expected the original SeedWorks attribute");
            }
            var hits = expected.Select(h => (h, span: h.Span(trees[h.Tree])))
                .OrderBy(x => x.h.Tree).ThenBy(x => x.span.Start).ThenBy(x => x.span.Length)
                .ThenBy(x => x.h.Id, StringComparer.Ordinal).ToArray();
            // Deliberately include compiler diagnostics, hidden diagnostics and analyzer crashes.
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
                if (d.Id != hit.Id || d.Severity != Rules[hit.Id].Severity || d.GetMessage() != hit.Message ||
                    d.Location.SourceTree != tree || d.Location.SourceSpan != span || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected {hit.Id} at {tree.FilePath}{span}: {hit.Message}, got {d}");
                CheckDescriptor(hit.Id, d.Descriptor);
                counts[d.Id]++;
            }
            if (actual.Length == 0) clean++;
        }

        Hit missing = new("QG210", "Write"), exception = new("QG210W", "Write"), wrongRead = new("QG204", "Read");
        Hit providerLeak = new("QG211", "Worker"), queryLeak = new("QG212", "Worker");
        Hit factory = new("QG202", "SaveHandler"), validator = new("QG203", "SaveHandler");
        Hit model = new("QG213", "new AccountAnemicModel()"), root = new("QG213", "new AccountAggregateRoot()");
        const string all = Markers + """
            record @AddCommand(int ClientId) : IValueObject;
            class SaveHandler {
                void Run(AmountValidator value) { Aggregate.CreateInstance(); _ = new AccountAnemicModel(); }
            }
            class Write : ICommandHandler {}
            [Other.CommandHandlerNoAggregate] class Skip : ICommandHandler {}
            class Read : IQueryHandler { public Read(IEventStoreRepository r) {} }
            class Worker { public Worker(IAggregateProvider<int,int> p, IQueryRepository<int,int> q) {} }
            """;
        Hit[] every = [new("QG201", "AddCommand"), new("QG206", "AddCommand"), new("QG209", "AddCommand"),
            factory, validator, model, missing, new("QG210W", "Skip"), wrongRead, providerLeak, queryLeak];
        await Check("AllRules", all, every);
        await Check("Production.Tests", all, every); // assembly name is not the path
        await Check("LowerCaseTests", all, every, "tests/Cases.cs");
        Hit[] inTests = every.Where(h => h.Id is not ("QG211" or "QG212" or "QG213")).ToArray();
        await Check("TestPath", all, inTests, "Domain.Tests/Cases.cs");
        await Check("TestsSubstring", all, inTests, "NotTestsAtAll/Production.cs");
        await Check("GeneratedFile", all, [], "Application.g.cs");
        await Check("GeneratedHeader", "// <auto-generated />\n" + all, []);

        // Base-list text is per declaration (201); VO and declared ClientId are per symbol (206/209).
        Hit command = new("QG201", "SaveCommand"), query = new("QG201", "FindQuery");
        Hit vo = new("QG206", "SaveCommand"), actor = new("QG209", "SaveCommand");
        await Check("Requests", "record SaveCommand(int Amount) : MediatR.IRequest<int>; class FindQuery : MediatR.IRequest<int> {}", []);
        await Check("MissingRequest", @"class @SaveCommand {} record FindQu\u0065ry;", [command, query]);
        await Check("NonTargets", "class SaveRequest : IValueObject { public int ClientId => 0; } class Findquery {} interface IAddCommand {}", []);
        await Check("StructRequests", "struct SaveCommand : IValueObject { public int ClientId => 1; } record struct FindQuery(int ClientId);", []);
        await Check("RequestSubstring", "class SaveCommand : IRequestFactory {}", []);
        await Check("NestedRequestText", "class FindQuery : System.Collections.Generic.List<MediatR.IRequest<int>> {}", []);
        await Check("RequestAlias", "using Port = MediatR.IRequest<int>; class SaveCommand : Port {}", [command]);
        await Check("RequestInherited", "class FindQuery : IIndirectRequest {}", [query]);
        await Check("PartialRequest", "partial class SaveCommand : MediatR.IRequest<int> {}", [command with { Tree = 1 }],
            part: "partial class SaveCommand {}");
        await Check("TwoMissingParts", "partial class SaveCommand {}", [command, command with { Tree = 1 }], part: "partial class SaveCommand {}");
        await Check("DirectValue", "record SaveCommand : MediatR.IRequest<int>, IValueObject;", [vo]);
        await Check("TransitiveValue", "class SaveCommand : IValue, MediatR.IRequest<int> {}", [vo]);
        await Check("ForeignValue", "class FindQuery : MediatR.IRequest<int>, Other.IValueObject {}", [new("QG206", "FindQuery")]);
        await Check("NestedValues", "record SaveCommand(Amount Value, IValueObject[] More) : MediatR.IRequest<int>;", []);
        await Check("QueryClientId", "record FindQuery(int ClientId) : MediatR.IRequest<int>;", []);
        await Check("PrivateStaticActor", "class SaveCommand : MediatR.IRequest<int> { private static int ClientId => 1; }", [actor]);
        await Check("ActorAsField", "class SaveCommand : MediatR.IRequest<int> { public int ClientId = 1; }", []);
        await Check("ActorInherited", "class SaveCommand : ActorDto, MediatR.IRequest<int> {}", []);
        await Check("ActorSimilarNames", "record SaveCommand(int clientId, int ActorId, int Subject, int OwnerId) : MediatR.IRequest<int>;", []);
        await Check("MarkerAndActorAcrossParts", "partial class SaveCommand : MediatR.IRequest<int> {}", [vo, actor],
            part: "partial class SaveCommand : MediatR.IRequest<int>, IValueObject { public int ClientId => 1; }");

        // Both 202 and 203 inspect descendant syntax, not the symbol of the receiver or the operation.
        static string Handler(string statements, string parameters = "") =>
            $"class SaveHandler {{ void Run({parameters}) {{ {statements} }} }}";
        await Check("EmptyHandler", "class SaveHandler {}", []);
        await Check("TwoFactoriesOneIssue", Handler("Aggregate.CreateInstance(); Aggregate.CreateInstance();"), [factory]);
        await Check("MemberGroup", Handler("System.Action make = Aggregate.CreateInstance; make();"), [factory]);
        await Check("FactoryAndValidatorNameof", Handler("_ = nameof(Aggregate.CreateInstance); _ = nameof(AmountValidator);"), [factory, validator]);
        await Check("GenericAggregate", Handler("Aggregate<int>.CreateInstance(null, null);"), []);
        await Check("QualifiedAggregate", Handler("global::Aggregate.CreateInstance();"), []);
        await Check("FactoryAlias", "using Factory = Aggregate;\n" + Handler("Factory.CreateInstance();"), []);
        await Check("ValidatorTwice", Handler("_ = new AmountValidator();", "AmountValidator check"), [validator]);
        await Check("LocalUnrelatedIdentifier", Handler("_ = logValidator;", "int logValidator"), [validator]);
        await Check("GenericValidator", Handler("_ = new AmountValidator<int>();"), []);
        await Check("AssertionAndIf", Handler("if (amount < 1) throw new System.Exception(); _ = new AmountAssertion();", "int amount"), []);
        await Check("RecordHandler", "record SaveHandler { void Run(AmountValidator x) { Aggregate.CreateInstance(); _ = new AccountAnemicModel(); } }", []);
        await Check("MarkerNotSuffix", Markers + "class Write : ICommandHandler { void Run(AmountValidator x) { Aggregate.CreateInstance(); _ = new AccountAnemicModel(); } }", [missing]);
        await Check("Descendants", "class SaveHandler { class Nested { void Run(AmountValidator x) { Aggregate.CreateInstance(); } } }", [factory, validator]);

        // 204 rejects specific public constructor dependencies, not all non-read ports or code in Handle.
        static string Read(string parameters) => Markers + $"class Read : IQueryHandler {{ public Read({parameters}) {{}} }}";
        await Check("ReadPorts", Read("IReadRepository<int,int> r, IQueryableReadRepository<int,int> q"), []);
        await Check("NoReadPort", Read(""), []);
        await Check("ActualQueryRepositoryName", Read("IQueryRepository<int,int> q"), [wrongRead]);
        await Check("CustomQueryRepository", Read("IAccountQueryRepository q"), [wrongRead]);
        await Check("EventStore", Read("IEventStoreRepository store"), [wrongRead]);
        await Check("AnemicRepository", Read("IAnemicModelRepository<int,int> r"), [wrongRead]);
        await Check("MixedReadPorts", Read("IReadRepository<int,int> r, IEventStoreRepository a, IAccountQueryRepository b"), [wrongRead]);
        await Check("PrivateStore", Markers + "class Read : IQueryHandler { private Read(IEventStoreRepository s) {} }", []);
        await Check("IndirectStore", Read("IHistory s, IEventStoreRepository[] stores"), []);
        await Check("StoreInMethod", Markers + "class Read : IQueryHandler { public void Handle(IEventStoreRepository store) {} }", []);
        await Check("TransitiveQueryMarker", Markers + "interface IReader : IQueryHandler {} record Read(IEventStoreRepository Store) : IReader;", [wrongRead]);
        await Check("ForeignQueryMarker", "class Read : Other.IQueryHandler { public Read(IEventStoreRepository r) {} }", [wrongRead]);

        // Exact symbol names rather than assignability or the Attribute-suffix convention.
        static string Write(string parameters, string attribute = "") =>
            Markers + attribute + $"class Write : ICommandHandler {{ public Write({parameters}) {{}} }}";
        const string provider = "IAggregateProvider<int,int> p", completion = "IAggregateProviderWithCompletion<int,int> p";
        const string repo = "IQueryRepository<int,int> q";
        await Check("Provider", Write(provider), []);
        await Check("OriginalAttributeShort", Write("", "[CommandHandlerNoAggregate]"), [missing], checkAttribute: true);
        await Check("OriginalAttributeFull", Write("", "[CommandHandlerNoAggregateAttribute]"), [missing], checkAttribute: true);
        await Check("OriginalAttributeAlias", "using CommandHandlerNoAggregate = " + Tactical + ".CommandHandlerNoAggregateAttribute;\n" +
            "[CommandHandlerNoAggregate] class Write : " + Tactical + ".ICommandHandler {}", [missing], checkAttribute: true);
        await Check("ForeignUnsuffixedAttribute", Write("", "[Other.CommandHandlerNoAggregate]"), [exception]);
        await Check("AttributeAndProvider", Write(provider, "[Other.CommandHandlerNoAggregate]"), []);
        await Check("CompletionOnly", Write(completion), [missing]);
        await Check("CompletionAndBase", Write(provider + ", IAggregateProviderWithCompletion<int,int> ready"), []);
        await Check("PrivateProvider", Markers + "class Write : ICommandHandler { private Write(IAggregateProvider<int,int> p) {} }", [missing]);
        await Check("OnePublicOverloadSuffices", Markers + "class Write : ICommandHandler { public Write() {} public Write(IAggregateProvider<int,int> p) {} }", []);
        await Check("WrappedProvider", Write("System.Func<IAggregateProvider<int,int>> factory"), [missing]);
        await Check("ProviderAlias", "using Port = IAggregateProvider<int,int>;\n" + Write("Port p"), []);
        await Check("ForeignNameOnly", Write("Other.IAggregateProvider p"), []);
        await Check("ForeignCommandMarker", "class Write : Other.ICommandHandler {}", [missing]);
        await Check("TransitiveCommandMarker", Markers + "interface IWriter : ICommandHandler {} record Write : IWriter;", [missing]);
        await Check("StructMarker", Markers + "struct Write : ICommandHandler {}", []);
        await Check("PartialInjection", Markers + "partial class Write : ICommandHandler {}", [],
            part: "partial class Write { public Write(IAggregateProvider<int,int> p) {} }");

        // 211 and 212 inspect the first path, across all public constructors of the class.
        static string Worker(string parameters) => $"class Worker {{ public Worker({parameters}) {{}} }}";
        await Check("LeakedProvider", Worker(provider), [providerLeak]);
        await Check("LeakedCompletion", Worker(completion), []);
        await Check("LeakedQueryRepository", Worker(repo), [queryLeak]);
        await Check("LeakedReadPorts", Worker("IReadRepository<int,int> r, IQueryableReadRepository<int,int> q, IAccountQueryRepository c"), []);
        await Check("LeakedHomonyms", Worker("Other.IAggregateProvider p, Other.IQueryRepository r"), [providerLeak, queryLeak]);
        await Check("NonpublicPorts", "class Worker { internal Worker(IAggregateProvider<int,int> p, IQueryRepository<int,int> q) {} }", []);
        await Check("MixedConstructorParts", "partial class Worker {}", [providerLeak, queryLeak],
            part: "partial class Worker { public Worker(IAggregateProvider<int,int> p, IQueryRepository<int,int> q) {} }", partPath: "Tests/Setup.cs");
        await Check("FirstLocationInTests", "partial class Worker {}", [], "Tests/Setup.cs",
            part: "partial class Worker { public Worker(IAggregateProvider<int,int> p, IQueryRepository<int,int> q) {} }");
        await Check("QueryWithProvider", Read(provider), [new("QG211", "Read")]);
        await Check("CommandWithQueryPort", Write(repo), [missing, new("QG212", "Write")]);
        await Check("CommandWithReadPort", Write(provider + ", IReadRepository<int,int> r"), []);
        await Check("DualRoles", Markers + "class Worker : ICommandHandler, IQueryHandler { public Worker(IAggregateProvider<int,int> p, IQueryRepository<int,int> q) {} }", [new("QG204", "Worker")]);

        // 213 is per forbidden creation or invocation, not per class. Owner text matters.
        await Check("ExplicitModels", Handler("_ = new AccountAnemicModel(); _ = new AccountAggregateRoot(); _ = new Other.TreeRoot();"),
            [model, root, new("QG213", "new Other.TreeRoot()")]);
        await Check("TargetTypedAndGeneric", Handler("AccountAggregateRoot r = new(); _ = r; _ = new AccountRoot<int>(); _ = new AccountState();"), []);
        await Check("ModelFactories", Handler("AccountAnemicModel.Create(); AccountAggregateRoot.CreateInstance();"),
            [new("QG213", "AccountAnemicModel.Create()"), new("QG213", "AccountAggregateRoot.CreateInstance()")]);
        await Check("UnrelatedOptions", Handler("o.WithRoot(); o.WithState(); o.Build();", "Options o"),
            [new("QG213", "o.WithRoot()"), new("QG213", "o.WithState()")]);
        await Check("OwnerSubstring", Handler("myBUILDEROptions.Build();", "Options myBUILDEROptions"), [new("QG213", "myBUILDEROptions.Build()")]);
        await Check("ConditionalAndMethodGroup", Handler("builder?.Build(); System.Action set = builder.WithState; set();", "Options builder"), []);
        await Check("NestedHandlersSameSpan", "class OuterHandler { class InnerHandler { void Run() { _ = new AccountAnemicModel(); } } }", [model, model]);
        await Check("HandlerPartialSyntax", "partial class SaveHandler { void First() { _ = new AccountAnemicModel(); } }", [model],
            part: "partial class SaveHandler { void Second() { _ = new AccountAggregateRoot(); } }", partPath: "Tests/More.cs");

        int runs = names.Count, diagnostics = counts.Values.Sum();
        if (runs != 90 || diagnostics != 108 || clean != 39 || counts.Values.Any(n => n == 0))
            throw new InvalidOperationException($"Application inventory changed: {runs} compilations, {clean} clean, {diagnostics} diagnostics: {string.Join(", ", counts)}");
        Console.WriteLine($"Application source OK: {runs} Roslyn compilations ({string.Join('/', Rules.Keys)}); {diagnostics} exact diagnostics");
    }
}
