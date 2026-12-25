using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;

// Run all seven original analyzers together. These controls describe their behavior, not service correctness.
internal static class ServicesControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.DomainServices";
    private sealed record Rule(string Analyzer, string Title, string Message);
    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG101"] = new("ProviderNotifierDecoratorAnalyzer", "AggregateProvider декорирует агрегат Notifier'ом",
            "AggregateProvider должен декорировать загруженный агрегат Notifier'ом (PipeTo/PipeNotifierToContract)"),
        ["QG102"] = new("ProviderDefaultModelAnalyzer", "Промах репозитория → DefaultAnemicModel",
            "AggregateProvider должен при промахе репозитория собирать агрегат из DefaultAnemicModel.Create (?? DefaultAnemicModel.Create)"),
        ["QG103"] = new("NotifierDecoratorAnalyzer", "Notifier декорирует агрегат и рассылает результат",
            "Notifier '{0}' должен реализовать интерфейс агрегата (I{Context}Aggregate или IAggregate<T>) и IObservable<AggregateResult<...>>, чтобы декорировать бизнес-методы и рассылать результат подписчикам"),
        ["QG104"] = new("BusAdapterAnalyzer", "BusAdapter только публикует",
            "BusAdapter должен только публиковать событие (IEventBus.Publish); сохранение (SaveEventAsync) — в отдельном подписчике шины (*EventStoreHandler), а не в BusAdapter"),
        ["QG105"] = new("RegisterDependenciesAnalyzer", "RegisterDependencies регистрирует провайдера и наблюдателя",
            "RegisterDependencies должен регистрировать и провайдера (RegisterType<...Provider>), и наблюдателя (IObserver<AggregateResult>)"),
        ["QG106"] = new("NoCustomInfrastructureAnalyzer", "Своя инфраструктура запрещена",
            "Тип '{0}' — самописная инфраструктура; используй библиотечный DigiTFactory (QG-106/QG-301)"),
        ["QG109"] = new("ProviderDiAnalyzer", "Конструктор провайдера — только библиотечные зависимости",
            "AggregateProvider должен инжектить IAnemicModelRepository/IEventStoreRepository (библиотечные) через конструктор, а не кастомные CommandDbContext/*Repository"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/02-domainservices.md#qg-" + id[2..];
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

    // Small compile-only API in a separate assembly: referencing a port must not declare it in the client (QG106).
    private const string Contracts = """
        using System.Threading.Tasks;
        public interface IAnemicModelRepository<T> { T Load(); }
        public interface IEventStoreRepository { Task SaveEventAsync(); }
        public interface IReadRepository<T> {}
        public interface IEventBusProducer { void Publish(); Task PublishAsync(); }
        public interface IEventBus : IEventBusProducer {}
        public class DefaultAnemicModel { public static DefaultAnemicModel Create() => new(); }
        public interface IAccountAggregate {}
        public interface IAggregate<T> {}
        public class AggregateResult<T,U> {}
        public interface Registry { void RegisterType<T>(); }
        public class AccountProvider {}
        public class CommandDbContext {}
        public class LocalCommandRepository<T> {}
        public class LocalReadRepository {}
        """;

    private sealed record Hit(string Id, string Type, bool InPart = false);
    private static readonly Hit NoDecorator = new("QG101", "AggregateProvider");
    private static readonly Hit NoDefault = new("QG102", "AggregateProvider");
    private static readonly Hit BadNotifier = new("QG103", "Notifier");
    private static readonly Hit BadBus = new("QG104", "BusAdapter");
    private static readonly Hit BadRegistration = new("QG105", "RegisterDependencies");
    private static readonly Hit BadDi = new("QG109", "AggregateProvider");

    public static async Task Verify(Assembly original)
    {
        if (original.GetName().Name != AssemblyName)
            throw new InvalidOperationException($"Expected {AssemblyName}, got {original.FullName}");
        var analyzers = Rules.Select(pair =>
        {
            var (id, rule) = pair;
            var type = original.GetType($"{AssemblyName}.{rule.Analyzer}", throwOnError: true)!;
            var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
            CheckDescriptor(id, analyzer.SupportedDiagnostics.Single());
            return analyzer;
        }).ToImmutableArray();
        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        var options = new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary);
        var api = CSharpCompilation.Create("ServicePorts", [CSharpSyntaxTree.ParseText(Contracts)], [core], options);
        if (!api.GetDiagnostics().IsEmpty)
            throw new InvalidOperationException(string.Join("\n", api.GetDiagnostics()));
        var ports = api.ToMetadataReference();
        int runs = 0, diagnostics = 0;
        async Task Check(string name, string source, Hit[] expected, string path = "Services.cs",
                         string? part = null, string partPath = "Part.cs")
        {
            var trees = new List<SyntaxTree> { CSharpSyntaxTree.ParseText(source, path: path) };
            if (part != null) trees.Add(CSharpSyntaxTree.ParseText(part, path: partPath));
            var compilation = CSharpCompilation.Create(name, trees, [core, ports], options);
            // Count all diagnostics, including compiler errors, warnings and analyzer failures.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => trees.IndexOf(d.Location.SourceTree!)).ThenBy(d => d.Location.SourceSpan.Start)
                .ThenBy(d => d.Id, StringComparer.Ordinal).ToArray();
            if (actual.Length != expected.Length)
                throw new InvalidOperationException($"{name}: expected {expected.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            for (int i = 0; i < expected.Length; i++)
            {
                var (id, type, inPart) = expected[i];
                var tree = trees[inPart ? 1 : 0];
                var span = tree.GetRoot().DescendantNodes().OfType<TypeDeclarationSyntax>()
                    .Single(t => t.Identifier.ValueText == type).Identifier.Span;
                // QG103 contains a literal unescaped {Context}; Roslyn returns the entire unformatted template.
                var message = id == "QG103" ? Format(id) : string.Format(CultureInfo.InvariantCulture, Format(id), type);
                var d = actual[i];
                if (d.Id != id || d.Severity != DiagnosticSeverity.Error || d.GetMessage() != message ||
                    d.Location.SourceTree != tree || d.Location.SourceSpan != span || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected {id} at {tree.FilePath}{span}: {message}, got {d}");
                CheckDescriptor(id, d.Descriptor);
            }
            runs++;
            diagnostics += actual.Length;
        }

        const string violations = """
            class @AggregateProvider {}
            class Not\u0069fier {}
            class BusAdapter {}
            class RegisterDependencies {}
            interface IRepository {}
            """;
        Hit[] all = [NoDecorator, NoDefault, BadDi, BadNotifier, BadBus, BadRegistration, new("QG106", "IRepository")];
        await Check("AllSeven", violations, all);
        await Check("Client.Tests", violations, all, "Tests/Services.cs");
        await Check("GeneratedHeader", "// <auto-generated />\n" + violations, []);
        await Check("GeneratedFile", violations, [], "Services.g.cs");
        await Check("SimilarNames", """
            class AccountAggregateProvider {} class AggregAteProvider {} class AccountNotifier {}
            class BusAdapterBase {} class RegisterDependenciesModule {} interface IAccountRepository {}
            """, []);
        await Check("NonTargets", """
            struct AggregateProvider {} interface Notifier {} record BusAdapter;
            record RegisterDependencies; record struct IRepository;
            """, []);
        await Check("RecordsAreClassSymbols", "record AggregateProvider; record Notifier; record IRepository;",
            [BadDi, BadNotifier, new("QG106", "IRepository")]);

        // QG101/102 check IdentifierNameSyntax in EACH class declaration, not loading or decoration.
        static string Provider(string body) => $$"""
            class AggregateProvider {
                public AggregateProvider(IEventStoreRepository store) {}
                {{body}}
            }
            """;
        await Check("LoadAndDecorate", """
            class AggregateProvider {
                readonly IAnemicModelRepository<DefaultAnemicModel> repo;
                public AggregateProvider(IAnemicModelRepository<DefaultAnemicModel> repo) => this.repo = repo;
                object PipeNotifierToContract(object model) => model;
                object Get() => PipeNotifierToContract(repo.Load() ?? DefaultAnemicModel.Create());
            }
            """, []);
        await Check("NoFallback", Provider("int PipeNotifier() => 0; int Get() => PipeNotifier();"), [NoDefault]);
        await Check("NoDecoration", Provider("object PipeTo() => DefaultAnemicModel.Create();"), [NoDecorator]);
        await Check("DeclarationsAndText", Provider("""
            string Notifier => "DefaultAnemicModel";
            int DefaultAnemicModel => 1; // PipeNotifierToContract
            """), [NoDecorator, NoDefault]);
        await Check("UnusedNames", Provider("""
            class Nested { string Name(int @Notifier) => nameof(Notifier) + nameof(DefaultAnemicModel); }
            """), []);
        await Check("GenericNames", Provider("""
            T PipeNotifier<T>() => default; T DefaultAnemicModel<T>() => default;
            int Get() => PipeNotifier<int>() + DefaultAnemicModel<int>();
            """), [NoDecorator, NoDefault]);
        await Check("GenericDeclaration", """
            class Holder { abstract class AggregateProvider<T> { public AggregateProvider(IAnemicModelRepository<T> r) {} } }
            """, [NoDecorator, NoDefault]);
        await Check("ProviderAliases", "using Empty = DefaultAnemicModel; using Notifier = System.Object;\n" +
            Provider("Notifier Get() => Empty.Create();"), [NoDefault]);
        await Check("PartsDoNotShareSyntax", """
            partial class AggregateProvider { int Call(int Notifier) => Notifier; }
            partial class BusAdapter { void Run(IEventBus bus) => bus.Publish(); }
            partial class RegisterDependencies { void Put(AccountProvider x) {} }
            """, [NoDefault, BadRegistration, NoDecorator with { InPart = true }, BadBus with { InPart = true },
                  BadRegistration with { InPart = true }], part: """
            partial class AggregateProvider { public AggregateProvider(IAnemicModelRepository<DefaultAnemicModel> r) {} }
            partial class BusAdapter {}
            partial class RegisterDependencies { void Put(int IObserver) { _ = IObserver; } }
            """);

        // QG103 uses AllInterfaces and simple names, not implementation bodies or assembly identity.
        const string observable = """
            class Notifier : IAccountAggregate, System.IObservable<AggregateResult<int,int>> {
                public System.IDisposable Subscribe(System.IObserver<AggregateResult<int,int>> o) => null;
            }
            """;
        await Check("BclObservableNoBroadcast", observable, []);
        await Check("MissingAggregate", observable.Replace("IAccountAggregate, ", ""), [BadNotifier]);
        await Check("MissingObservable", "class Container { abstract class Notifier<T> : IAggregate<T> {} }", [BadNotifier]);
        await Check("WrongPayload", observable.Replace("AggregateResult<int,int>", "object"), [BadNotifier]);
        await Check("WrongSuffix", observable.Replace("IAccountAggregate", "IRoot") + " interface IRoot {}", [BadNotifier]);
        await Check("AliasedWrongPayload", "using AggregateResult = System.Object;\n" +
            observable.Replace("AggregateResult<int,int>", "AggregateResult"), [BadNotifier]);
        await Check("ForeignInheritedContracts", """
            namespace Other { interface NotAnAggregate {} interface IObservable<T> {} class AggregateResult {} }
            interface ICombined : Other.NotAnAggregate, Other.IObservable<Other.AggregateResult> {}
            class Base : ICombined {} class Notifier : Base {}
            """, []);
        await Check("WrongObservableArity", """
            interface IObservable<T,U> {} class Notifier : IAggregate<int>, IObservable<AggregateResult<int,int>,int> {}
            """, [BadNotifier]);
        await Check("PartsShareInterfaces", "partial class Notifier : IAccountAggregate {}", [],
            part: "interface IObservable<T> {} partial class Notifier : IObservable<AggregateResult<int,int>> {}");
        await Check("PartialSymbolOnce", "partial class Notifier {} partial interface IRepository {}",
            [BadNotifier, new("QG106", "IRepository")], part: "partial class Notifier {} partial interface IRepository {}");

        // QG104 cares about Publish OR IEventBus and rejects even a single SaveEventAsync identifier.
        await Check("SeparateHandler", """
            class BusAdapter { void Send(IEventBusProducer bus) => bus.Publish(); }
            class AccountEventStoreHandler { async System.Threading.Tasks.Task Save(IEventStoreRepository store) => await store.SaveEventAsync(); }
            """, []);
        await Check("AsyncProducerOnly", """
            class BusAdapter { async System.Threading.Tasks.Task Send(IEventBusProducer bus) => await bus.PublishAsync(); }
            """, [BadBus]);
        await Check("AsyncBus", """
            class BusAdapter { async System.Threading.Tasks.Task Send(IEventBus bus) => await bus.PublishAsync(); }
            """, []);
        await Check("NoPublication", "class BusAdapter { void Ignore(IEventBus unused) {} }", []);
        await Check("UnrelatedPublish", "class BusAdapter { int P(int Publish) => Publish; }", []);
        await Check("GenericPublish", "class BusAdapter { void Publish<T>() {} void Run() => Publish<int>(); }", [BadBus]);
        await Check("OnlySave", "class BusAdapter { void Save(IEventStoreRepository s) => _ = s.SaveEventAsync(); }", [BadBus]);
        await Check("SaveAndPublish", """
            class BusAdapter { async System.Threading.Tasks.Task Send(IEventBus bus, IEventStoreRepository store) {
                await store.SaveEventAsync(); bus.Publish(); await store.SaveEventAsync();
            } }
            """, [BadBus]);
        await Check("GenericSaveAndPublish", """
            interface Sink { System.Threading.Tasks.Task SaveEventAsync<T>(); }
            class BusAdapter { async System.Threading.Tasks.Task Send(IEventBus bus, Sink store) {
                await store.SaveEventAsync<int>(); bus.Publish();
            } }
            """, []);
        await Check("NestedSaveReference", """
            class BusAdapter {
                void Send(IEventBus bus) => bus.Publish();
                class Nested { string Tag => nameof(IEventStoreRepository.SaveEventAsync); }
            }
            """, [BadBus]);
        await Check("IndirectSave", """
            class Sink { public void Save(IEventStoreRepository s) => _ = s.SaveEventAsync(); }
            class BusAdapter { void Run(IEventBus bus, Sink sink, IEventStoreRepository s) { sink.Save(s); bus.Publish(); } }
            """, []);

        // QG105 ignores GenericNameSyntax, including System.IObserver<T> itself, but accepts aliases.
        const string registration = """
            class RegisterDependencies {
                void Add(Registry r) { r.RegisterType<AccountProvider>(); r.RegisterType<IObserver>(); }
            }
            """;
        const string observer = "System.IObserver<AggregateResult<int,int>>";
        await Check("ObserverAlias", $"using IObserver = {observer};\n" + registration, []);
        await Check("BclGenericObserver", registration.Replace("IObserver", observer), [BadRegistration]);
        await Check("NoProvider", "class RegisterDependencies { void Add(int IObserver) { _ = IObserver; } }", [BadRegistration]);
        await Check("NoObserver", "class RegisterDependencies { void Add(AccountProvider p) {} }", [BadRegistration]);
        await Check("NoRegistrations", """
            class RegisterDependencies { string Names(int FakeProvider, int IObserver) => nameof(FakeProvider) + nameof(IObserver); }
            """, []);
        await Check("GenericProvider", """
            class FakeProvider<T> {} class RegisterDependencies { void Add(FakeProvider<int> p, int IObserver) { _ = IObserver; } }
            """, [BadRegistration]);

        // QG106 checks declarations of ten exact names, not implementations of the ports.
        await Check("ForbiddenNames", """
            namespace Local;
            interface IRepository {} class IReadRepository<T> {} interface IQueryRepository {} class ICommandRepository {}
            interface IEventBus {} interface IAnemicModelRepository<T> {} interface ICommandDbContext {}
            class Nested { interface IBusAdapter {} abstract class INotifier {} } record IReadModelStore;
            """, [new("QG106", "IRepository"), new("QG106", "IReadRepository"), new("QG106", "IQueryRepository"),
                  new("QG106", "ICommandRepository"), new("QG106", "IEventBus"), new("QG106", "IAnemicModelRepository"),
                  new("QG106", "ICommandDbContext"), new("QG106", "IBusAdapter"), new("QG106", "INotifier"),
                  new("QG106", "IReadModelStore")]);
        await Check("LocalImplementations", """
            class LocalBus : IEventBus { public void Publish() {} public System.Threading.Tasks.Task PublishAsync() => null; }
            class LocalStore : IAnemicModelRepository<int>, IReadRepository<int> { public int Load() => 0; }
            interface IEventStoreRepositoryExtra {} interface IEventBusProducerExtra {}
            """, []);
        await Check("OutsideForbiddenSet", "namespace Local { interface IEventStoreRepository {} interface IEventBusProducer {} }", []);
        await Check("DigiTFactory.Libraries.SeedWorks", "interface IRepository {}", []);
        await Check("DigiTFactory.LibrariesFake", "interface IRepository {} class BusAdapter {}", [BadBus]);
        await Check("digitfactory.Libraries", "namespace DigiTFactory.Libraries { interface IRepository {} }",
            [new("QG106", "IRepository")]);

        // QG109 unions PUBLIC constructors and uses resolved symbol names, including aliases and foreign names.
        static string Inject(string constructors) => $$"""
            class AggregateProvider {
                string Hint(int Notifier) => nameof(Notifier) + nameof(DefaultAnemicModel);
                {{constructors}}
            }
            """;
        const string good = "public AggregateProvider(IEventStoreRepository store) {}";
        await Check("NoBusRequired", Inject(good), []);
        await Check("BusOnly", Inject("public AggregateProvider(IEventBus bus) {}"), [BadDi]);
        await Check("PrivateRepository", Inject("private AggregateProvider(IAnemicModelRepository<int> r) {}"), [BadDi]);
        await Check("PublicOverloads", Inject("public AggregateProvider() {}" + good), []);
        await Check("PrivateCustom", Inject(good + "private AggregateProvider(CommandDbContext db) {}"), []);
        foreach (var custom in new[] { "CommandDbContext", "LocalCommandRepository<int>", "LocalReadRepository", "IReadRepository<int>" })
            await Check("ForbiddenOverload_" + custom.Split('<')[0], Inject(good + $"public AggregateProvider({custom} value) {{}}"), [BadDi]);
        await Check("AliasedRepository", "using Store = IAnemicModelRepository<int>;\n" + Inject("public AggregateProvider(Store store) {}"), []);
        await Check("WrongAlias", "using IAnemicModelRepository = System.Object;\n" + Inject("public AggregateProvider(IAnemicModelRepository r) {}"), [BadDi]);
        await Check("ForeignRepository", "namespace Fake { class IEventStoreRepository {} }\n" +
            Inject("public AggregateProvider(Fake.IEventStoreRepository r) {}"), []);
        await Check("WrappedRepository", Inject("public AggregateProvider(IEventStoreRepository[] stores) {}"), [BadDi]);
        await Check("GeneratedFirstLocation", "partial class AggregateProvider {} partial class Notifier {}",
            [NoDecorator with { InPart = true }, NoDefault with { InPart = true }], "Services.g.cs",
            part: "partial class AggregateProvider {} partial class Notifier {}");
        await Check("GeneratedConstructor", "partial class AggregateProvider {}", [NoDecorator, NoDefault],
            part: "partial class AggregateProvider { public AggregateProvider(IAnemicModelRepository<DefaultAnemicModel> r) {} }",
            partPath: "Part.g.cs");
        if (runs != 64 || diagnostics != 72)
            throw new InvalidOperationException($"Services inventory changed: {runs} compilations, {diagnostics} diagnostics");
        Console.WriteLine($"Services source OK: {runs} Roslyn compilations ({string.Join('/', Rules.Keys)}); {diagnostics} exact diagnostics");
    }
}
