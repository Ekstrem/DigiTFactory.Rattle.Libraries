using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;

// Run all four original symbol analyzers together, including colliding reports on partial types.
internal static class FactoryControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.Domain";
    private const string Contracts = """
        public interface IAggregate {}
        public interface IAnemicModel<T> {}
        public class AggregateResult<T, U> {}
        """;

    private sealed record Rule(string Analyzer, string Title, string Message);
    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG005"] = new("AggregateFactoryAnalyzer", "Агрегат: приватный конструктор + статическая фабрика",
            "Агрегат '{0}' должен иметь приватный конструктор и статическую фабрику Create/CreateInstance"),
        ["QG007"] = new("AggregateResultReturnAnalyzer", "Бизнес-метод возвращает AggregateResult",
            "Метод '{0}.{1}' не возвращает AggregateResult — бизнес-метод агрегата должен возвращать AggregateResult<TBC, TAM>"),
        ["QG012"] = new("AnemicModelFactoryAnalyzer", "Начальное состояние через фабрику Create(Guid)",
            "Тип '{0}' должен иметь статическую фабрику Create/CreateInstance(Guid id) для начального (пустого) состояния агрегата"),
        ["QG020"] = new("InternalImplementationAnalyzer", "Реализация модели internal",
            "Тип '{0}' публичен, но лежит в Implementation — реализация должна быть internal (наружу только абстракции)"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/01-domain.md#qg-" + id[2..];
    private static string Format(string id) => Rules[id].Message + " | QG: " + Help(id);

    private sealed record Hit(string Id, string Type, string? Method = null, bool InPart = false, bool Synthesized = false);

    public static async Task Verify(Assembly original)
    {
        if (original.GetName().Name != AssemblyName)
            throw new InvalidOperationException($"Expected {AssemblyName}, got {original.FullName}");
        var analyzers = Rules.Select(pair =>
        {
            var (id, rule) = pair;
            var type = original.GetType($"{AssemblyName}.{rule.Analyzer}", throwOnError: true)!;
            var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
            var d = analyzer.SupportedDiagnostics.Single();
            if (d.Id != id || d.DefaultSeverity != DiagnosticSeverity.Error || !d.IsEnabledByDefault ||
                d.Category != "DigiTFactory" || d.Title.ToString() != rule.Title ||
                d.HelpLinkUri != Help(id) || d.MessageFormat.ToString() != Format(id))
                throw new InvalidOperationException($"Unexpected {rule.Analyzer} descriptor for {id}");
            return analyzer;
        }).ToImmutableArray();

        var contracts = CSharpSyntaxTree.ParseText(Contracts, path: "Contracts.cs");
        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        int runs = 0, diagnostics = 0;
        async Task Check(string name, string source, Hit[] expected, string path = "Factory.cs",
                         string? part = null, string partPath = "Part.cs")
        {
            var trees = new List<SyntaxTree> { contracts, CSharpSyntaxTree.ParseText(source, path: path) };
            if (part != null) trees.Add(CSharpSyntaxTree.ParseText(part, path: partPath));
            var compilation = CSharpCompilation.Create(name, trees, [core],
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            // No filtering: compiler diagnostics, analyzer exceptions and extra reports all fail the control.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => trees.IndexOf(d.Location.SourceTree!)).ThenBy(d => d.Location.SourceSpan.Start)
                .ThenBy(d => d.Id, StringComparer.Ordinal).ThenBy(d => d.GetMessage(), StringComparer.Ordinal).ToArray();
            if (actual.Length != expected.Length)
                throw new InvalidOperationException($"{name}: expected {expected.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            for (int i = 0; i < expected.Length; i++)
            {
                var (id, type, method, inPart, synthesized) = expected[i];
                var tree = trees[inPart ? 2 : 1];
                // Disambiguate type names from constructors, return types and references to the same type.
                var declaration = tree.GetRoot().DescendantNodes().OfType<TypeDeclarationSyntax>()
                    .Single(t => t.Identifier.ValueText == type);
                var span = method == null || synthesized ? declaration.Identifier.Span : declaration.Members
                    .OfType<MethodDeclarationSyntax>().Single(m => m.Identifier.ValueText == method).Identifier.Span;
                var message = string.Format(CultureInfo.InvariantCulture, Format(id), type, method);
                var d = actual[i];
                if (d.Id != id || d.Severity != DiagnosticSeverity.Error || d.GetMessage() != message ||
                    d.Descriptor.HelpLinkUri != Help(id) || d.Location.SourceTree != tree ||
                    d.Location.SourceSpan != span || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected {id} at {tree.FilePath}{span}: {message}, got {d}");
            }
            runs++;
            diagnostics += actual.Length;
        }

        const string violations = """
            namespace App.Implementation;
            public class @AnemicModel : IAggregate { public void @Apply() {} }
            """;
        await Check("AllFour", violations, [new("QG005", "AnemicModel"), new("QG012", "AnemicModel"),
            new("QG020", "AnemicModel"), new("QG007", "AnemicModel", "Apply")]);
        await Check("GeneratedHeader", "// <auto-generated />\n" + violations, []);
        await Check("GeneratedFile", violations, [], "Factory.g.cs");
        await Check("Conventional", """
            namespace App.Implementation;
            internal class Order : IAggregate {
                private Order() {}
                public static Order CreateInstance() => new();
                public AggregateResult<int, AnemicModel> Apply() => new();
            }
            class AnemicModel : IAnemicModel<int> { public static AnemicModel Create(System.Guid id) => new(); }
            record DefaultAnemicModel(System.Guid Id) {
                public static DefaultAnemicModel CreateInstance(System.Guid id) => new(id);
            }
            """, []);

        // QG005 needs ANY qualifying instance constructor. It does not check factory parameters or return type.
        await Check("AcceptedConstructors", """
            class Internal : IAggregate { internal Internal() {} public static void Create() {} }
            class Restricted : IAggregate { private protected Restricted() {} public static int CreateInstance(int n) => n; }
            class Mixed : IAggregate { public Mixed() {} private Mixed(int n) {} public static T Create<T>() => default; }
            """, []);
        await Check("RejectedConstructors", """
            class Implicit : IAggregate { public static void Create() {} }
            class Public : IAggregate { public Public() {} public static void Create() {} }
            class Protected : IAggregate { protected Protected() {} public static void Create() {} }
            class Either : IAggregate { protected internal Either() {} public static void Create() {} }
            class StaticOnly : IAggregate { static StaticOnly() {} public static void Create() {} }
            abstract class Abstract : IAggregate { public static void Create() {} }
            """, [new("QG005", "Implicit"), new("QG005", "Public"), new("QG005", "Protected"),
                  new("QG005", "Either"), new("QG005", "StaticOnly"), new("QG005", "Abstract")]);
        await Check("RejectedFactories", """
            class Absent : IAggregate { private Absent() {} }
            class Hidden : IAggregate { private Hidden() {} internal static void Create() {} private static void CreateInstance() {} }
            class Instance : IAggregate { private Instance() {} public Instance Create() => this; }
            class Similar : IAggregate { private Similar() {} public static void create() {} public static void CreateInstanceAsync() {} }
            class Property : IAggregate { private Property() {} public static Property Create => new(); }
            """, [new("QG005", "Absent"), new("QG005", "Hidden"), new("QG005", "Instance"),
                  new("QG007", "Instance", "Create"), new("QG005", "Similar"), new("QG005", "Property")]);

        // Only a sealed record gets a private copy constructor. Both have five ordinary methods at the type name.
        static IEnumerable<Hit> RecordMethods(string type) =>
            new[] { "<Clone>$", "Equals", "Equals", "GetHashCode", "ToString" }
                .Select(method => new Hit("QG007", type, method, Synthesized: true));
        await Check("RecordAggregates", """
            record Open : IAggregate { public static void Create() {} }
            sealed record Closed : IAggregate { public static void Create() {} }
            """, [new("QG005", "Open"), .. RecordMethods("Open"), .. RecordMethods("Closed")]);

        // Markers follow simple interface names (also inherited); factory and business methods must be declared here.
        await Check("InheritedMarkerNotMembers", """
            namespace Other { interface IAggregate<T, U> {} }
            interface IOrder : Other.IAggregate<int, int> {}
            class Parent : IOrder {
                internal Parent() {}
                public static void Create() {}
                public void Original() {}
            }
            class Child : Parent { private Child() {} public void Change() {} }
            """, [new("QG007", "Parent", "Original"), new("QG005", "Child"), new("QG007", "Child", "Change")]);
        await Check("NotAnAggregate", """
            interface IAggregateRoot {}
            class OrderAggregate : IAggregateRoot { public void Change() {} }
            interface IOrder : IAggregate { void Change(); }
            struct State : IAggregate { public void Change() {} }
            namespace Other { class IAggregate {} class Order : IAggregate { public void Change() {} } }
            namespace Local { using IAggregate = IAggregateRoot; class Order : IAggregate { public void Change() {} } }
            """, []);

        // QG007 accepts a prefix on the return symbol's simple name, not a suffix, base type or wrapped result.
        await Check("ResultPrefixes", """
            using Alias = Other.AggregateResultExtra<int>;
            namespace Other { class AggregateResultExtra<T> {} class AggregateResult {} }
            class Order : IAggregate {
                private Order() {}
                public static void Create() {}
                public Alias First() => new();
                public Other.AggregateResult Second() => new();
                public AggregateResultFake Third<AggregateResultFake>() => default;
            }
            """, []);
        await Check("ResultLookalikes", """
            using AggregateResultAlias = System.Int32;
            class MyAggregateResult : AggregateResult<int, int> {}
            class Aggregateresult {}
            class Order : IAggregate {
                private Order() {}
                public static void Create() {}
                public MyAggregateResult Suffix() => new();
                public Aggregateresult Case() => new();
                public AggregateResultAlias Alias() => 0;
                public AggregateResult<int, int>[] Array() => null;
                public System.Threading.Tasks.Task<AggregateResult<int, int>> Wrapped() => null;
            }
            """, [new("QG007", "Order", "Suffix"), new("QG007", "Order", "Case"), new("QG007", "Order", "Alias"),
                  new("QG007", "Order", "Array"), new("QG007", "Order", "Wrapped")]);
        await Check("PublicOrdinaryOnly", """
            interface IView { int Inspect(); }
            class Order : IAggregate, IView {
                private Order() {}
                public static void Create() {}
                internal void Change() {}
                protected void InspectCore() {}
                private void Reset() {}
                public static int Count() => 0;
                public int Id => 0;
                public int this[int index] => index;
                int IView.Inspect() => 0;
                public void GetValueObjects() {}
                public int GetValueObjects<T>(T arg) => 0;
            }
            """, []);
        await Check("ExactExemption", """
            class Order : IAggregate {
                private Order() {}
                public static void Create() {}
                public void getValueObjects() {}
                public void GetValueObjectsAsync() {}
                public override string ToString() => "";
            }
            """, [new("QG007", "Order", "getValueObjects"), new("QG007", "Order", "GetValueObjectsAsync"),
                  new("QG007", "Order", "ToString")]);

        // QG012 selects two exact class names, not an interface or suffix. Only the first parameter's type name matters.
        await Check("ModelNames", """
            class OrderAnemicModel : IAnemicModel<int> {}
            class DefaultAnemicModelExtra {} class Anemicmodel {}
            struct AnemicModel {} interface DefaultAnemicModel {}
            """, []);
        await Check("ModelKinds", """
            record AnemicModel;
            class Holder { abstract class DefaultAnemicModel<T> {} }
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);
        await Check("ModelFactoryVisibility", """
            class AnemicModel { public void Create(System.Guid id) {} }
            class DefaultAnemicModel {
                internal static void Create(System.Guid id) {}
                private static void CreateInstance(System.Guid id) {}
            }
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);
        await Check("ModelFactoryNames", """
            class AnemicModel { public static void create(System.Guid id) {} }
            class DefaultAnemicModel { public static void CreateInstanceAsync(System.Guid id) {} }
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);
        await Check("GuidPosition", """
            class AnemicModel : IAggregate { private AnemicModel() {} public static void Create() {} }
            class DefaultAnemicModel { public static void CreateInstance(int x, System.Guid id) {} }
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);
        await Check("GuidWrapped", """
            class AnemicModel { public static void Create(System.Guid? id) {} }
            class DefaultAnemicModel { public static void CreateInstance(params System.Guid[] ids) {} }
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);
        await Check("GuidAliasAndOverload", """
            using Key = System.Guid;
            class AnemicModel {
                public static void Create(int id) {}
                public static void @Create(ref Key key, int extra) {}
            }
            class DefaultAnemicModel { public static int CreateInstance(Key other = default) => 0; }
            """, []);
        await Check("GuidLookalikes", """
            namespace Other { class Guid<T> {} }
            class AnemicModel { public static void Create(Other.Guid<int> key) {} }
            class DefaultAnemicModel { public static void CreateInstance<Guid>(Guid key) {} }
            """, []);
        await Check("MisleadingGuidAndInheritedFactory", """
            using Guid = System.Int32;
            class AnemicModel { public static void Create(Guid id) {} }
            class Base { public static void CreateInstance(System.Guid id) {} }
            class DefaultAnemicModel : Base {}
            """, [new("QG012", "AnemicModel"), new("QG012", "DefaultAnemicModel")]);

        // QG020 uses a case-sensitive namespace substring and declared (not effective) public accessibility.
        await Check("NamespaceSubstring", """
            namespace App.PreImplementationDetails.More;
            public static class Utilities {}
            public abstract class Base {}
            public record Snapshot;
            internal class Outer { public class Nested {} }
            """, [new("QG020", "Utilities"), new("QG020", "Base"), new("QG020", "Snapshot"), new("QG020", "Nested")]);
        await Check("NamespaceExclusions", """
            namespace Implementation {
                internal class Hidden {} class Implicit {}
                public interface IView {} public struct State {} public record struct Value(int Id);
            }
            namespace App.implementation { public class Lower {} }
            namespace App { public class Implementation { public class Inner {} } }
            """, [], "src/Implementation/Factory.cs");
        await Check("FileOnly", "public class Visible {}", [], @"src\Implementation\Visible.cs");

        await Check("PartialLocations", """
            namespace App.Implementation;
            partial class DefaultAnemicModel { public void First() {} }
            """, [new("QG005", "DefaultAnemicModel"), new("QG012", "DefaultAnemicModel"),
                  new("QG020", "DefaultAnemicModel"), new("QG007", "DefaultAnemicModel", "First"),
                  new("QG007", "DefaultAnemicModel", "Second", InPart: true)], part: """
            namespace App.Implementation;
            public partial class DefaultAnemicModel : IAggregate { public int Second() => 0; }
            """);
        await Check("PartialMembers", "partial class AnemicModel : IAggregate { private AnemicModel() {} }", [],
            part: "partial class AnemicModel { public static void Create(System.Guid id) {} }");
        await Check("GeneratedMembers", "partial class AnemicModel : IAggregate { public void User() {} }",
            [new("QG007", "AnemicModel", "User")], part: """
            partial class AnemicModel {
                private AnemicModel() {}
                public static void CreateInstance(System.Guid id) {}
                public void Generated() {}
            }
            """, partPath: "Part.g.cs");
        await Check("GeneratedFirstLocation", """
            namespace App.Implementation;
            public partial class AnemicModel : IAggregate { public void Generated() {} }
            """, [new("QG007", "AnemicModel", "User", InPart: true)], "Factory.g.cs", part: """
            namespace App.Implementation;
            partial class AnemicModel { public void User() {} }
            """);
        Console.WriteLine($"Factories source OK: {runs} Roslyn compilations ({string.Join('/', Rules.Keys)}); {diagnostics} exact diagnostics");
    }
}
