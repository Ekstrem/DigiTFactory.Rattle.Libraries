using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.Diagnostics;

// Characterize the pinned analyzers together, including multiple errors at the same identifier.
internal static class DomainTypeControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.Domain";
    private const string Implementation = "src/Implementation/Types.cs";

    // Minimal marker graph, not SeedWorks behavior. Keep the definitions out of the suffix checks.
    private const string Markers = """
        interface IAnemicModel<T> {}
        interface IAggregateRoot<T> : IValueObject {}
        interface IValueObject {}
        namespace Other {
            interface IAnemicModel {}
            interface IAggregateRoot<T, U> {}
            interface IValueObject<T> {}
        }
        """;

    private sealed record Rule(string Analyzer, string Title, string Message);
    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG006"] = new("NoPublicSetterAnalyzer", "Иммутабельность домена",
            "Публичный setter в реализации домена запрещён (QG-006)"),
        ["QG010"] = new("AnemicModelMarkerAnalyzer", "Анемичная модель наследует IAnemicModel",
            "Интерфейс '{0}' (имя *AnemicModel) должен наследовать IAnemicModel<TBC>"),
        ["QG011"] = new("NoMutableAnemicModelAnalyzer", "Анемичная модель иммутабельна",
            "AnemicModel '{0}' имеет публичный setter '{1}' — анемичная модель должна быть иммутабельной (без сеттеров)"),
        ["QG013"] = new("AggregateRootMarkerAnalyzer", "Корень агрегата реализует IAggregateRoot",
            "Тип '{0}' (имя *Root) должен реализовать IAggregateRoot<TBC>, а не только IValueObject"),
        ["QG014"] = new("ValueObjectMarkerAnalyzer", "VO реализует IValueObject",
            "Тип '{0}' (имя *ValueObject/*Value) должен реализовать IValueObject"),
        ["QG015"] = new("NoMutableValueObjectAnalyzer", "Value Object иммутабелен",
            "VO '{0}' имеет публичный setter '{1}' — Value Object должен быть иммутабельным (без сеттеров)"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/01-domain.md#qg-" + id[2..];
    private static string Format(string id) => Rules[id].Message + " | QG: " + Help(id);

    private sealed record Hit(string Id, string Token, params string[] Arguments);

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

        var markers = CSharpSyntaxTree.ParseText(Markers, path: "Markers.g.cs");
        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        int runs = 0, diagnostics = 0;
        async Task Check(string name, string source, Hit[] expected, string path = "Types.cs", string? companion = null)
        {
            var tree = CSharpSyntaxTree.ParseText(source, path: path);
            var trees = new List<SyntaxTree> { markers, tree };
            if (companion != null) trees.Add(CSharpSyntaxTree.ParseText(companion, path: "Companion.cs"));
            var compilation = CSharpCompilation.Create(name, trees, [core],
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            // No ID filter: compiler diagnostics, analyzer failures and extra reports must fail the probe.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => d.Location.SourceSpan.Start).ThenBy(d => d.Id, StringComparer.Ordinal).ToArray();
            if (actual.Length != expected.Length)
                throw new InvalidOperationException($"{name}: expected {expected.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            var tokens = tree.GetRoot().DescendantTokens().ToArray();
            for (int i = 0; i < expected.Length; i++)
            {
                var (id, token, arguments) = expected[i];
                var matches = tokens.Where(t => t.Text == token).ToArray();
                if (matches.Length != 1)
                    throw new InvalidOperationException($"{name}: missing or ambiguous token {token}");
                var span = matches[0].Span;
                var message = string.Format(CultureInfo.InvariantCulture, Format(id), arguments);
                var d = actual[i];
                if (d.Id != id || d.Severity != DiagnosticSeverity.Error || d.GetMessage() != message ||
                    d.Descriptor.HelpLinkUri != Help(id) || d.Location.SourceTree != tree ||
                    d.Location.SourceSpan != span || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected {id} at {path}{span}: {message}, got {d}");
            }
            runs++;
            diagnostics += actual.Length;
        }

        const string violations = """
            interface InvoiceAnemicModel {}
            interface InvoiceRoot : IValueObject {}
            class AmountValue {}
            record PriceValueObject;
            class Snapshot : IAnemicModel<int>, IValueObject { public int Count { get; set; } }
            """;
        await Check("AllSix", violations, [
            new("QG010", "InvoiceAnemicModel", "InvoiceAnemicModel"), new("QG013", "InvoiceRoot", "InvoiceRoot"),
            new("QG014", "AmountValue", "AmountValue"), new("QG014", "PriceValueObject", "PriceValueObject"),
            new("QG006", "Count"), new("QG011", "Count", "Snapshot", "Count"), new("QG015", "Count", "Snapshot", "Count")
        ], Implementation);
        await Check("GeneratedHeader", "// <auto-generated />\n" + violations, [], Implementation);
        await Check("GeneratedFile", violations, [], "src/Implementation/Types.g.cs");

        await Check("Direct", """
            interface IOrderAnemicModel : IAnemicModel<int> {}
            interface IOrderRoot : IAggregateRoot<int> {}
            class CostValueObject : IValueObject {}
            record CodeValue(int Number) : IOrderRoot;
            """, []);
        await Check("ExactSuffixAndCase", """
            interface IOrderAnemicModelExtra {} interface IOrderAnemicmodel {}
            interface IOrderRoots {} interface IOrderroot {}
            class CostValues {} class Costvalue {} class CostValueObjects {} class CostValueobject {}
            """, []);
        await Check("TypeKinds", """
            class FakeRoot {} record FakeAnemicModel;
            interface IFakeValueObject {} struct FakeValue {} record struct PointValue(int X);
            struct State : IAnemicModel<int>, IValueObject { public int Number { get; set; } }
            interface IState : IAnemicModel<int>, IValueObject { int Amount { get; set; } }
            """, []);
        await Check("BareSuffixes", """
            interface AnemicModel<T> {} interface Root {} abstract class Value {} class ValueObject<T> {}
            """, [new("QG010", "AnemicModel", "AnemicModel"), new("QG013", "Root", "Root"),
                  new("QG014", "Value", "Value"), new("QG014", "ValueObject", "ValueObject")]);
        await Check("NotOwnMarker", "namespace Local { interface IAnemicModel {} interface IAggregateRoot {} }",
            [new("QG010", "IAnemicModel", "IAnemicModel"), new("QG013", "IAggregateRoot", "IAggregateRoot")]);
        await Check("NestedEscapedNames", """
            class Container {
                interface @InnerAnemicModel {} interface InnerR\u006Fot {} class @InnerValue {}
                class @State : IValueObject { public int @event { get; set; } }
            }
            """, [new("QG010", "@InnerAnemicModel", "InnerAnemicModel"), new("QG013", @"InnerR\u006Fot", "InnerRoot"),
                  new("QG014", "@InnerValue", "InnerValue"), new("QG006", "@event"), new("QG015", "@event", "State", "event")], Implementation);

        // Implements compares simple interface names, including transitive ones, not namespace or arity.
        await Check("OtherNamespaceAndArity", """
            interface IRowAnemicModel : Other.IAnemicModel {}
            interface IRowRoot : Other.IAggregateRoot<int, int> {}
            class RowValue : Other.IValueObject<int>, IRowAnemicModel { public int Size { get; set; } }
            """, [new("QG011", "Size", "RowValue", "Size"), new("QG015", "Size", "RowValue", "Size")]);
        await Check("Aliases", """
            using Model = IAnemicModel<int>;
            using Root = IAggregateRoot<int>;
            using Value = IValueObject;
            interface IRowAnemicModel : Model {}
            interface IRowRoot : Root {}
            class RowValueObject : Model, Value { public int Units { get; set; } }
            """, [new("QG011", "Units", "RowValueObject", "Units"), new("QG015", "Units", "RowValueObject", "Units")]);
        await Check("MisleadingAliases", """
            interface Unrelated {}
            namespace Local {
                using IAnemicModel = Unrelated;
                using IAggregateRoot = Unrelated;
                using IValueObject = Unrelated;
                interface IRowAnemicModel : IAnemicModel {}
                interface IRowRoot : IAggregateRoot {}
                class RowValue : IValueObject { public int Units { get; set; } }
                class Row : IAnemicModel { public int Size { get; set; } }
            }
            """, [new("QG010", "IRowAnemicModel", "IRowAnemicModel"), new("QG013", "IRowRoot", "IRowRoot"),
                  new("QG014", "RowValue", "RowValue")]);
        await Check("InheritedMarkersDeclaredPropertiesOnly", """
            interface IRowAnemicModel : IModelBase {}
            interface IRowRoot : IRootBase {}
            abstract class Parent : IRowAnemicModel, IRowRoot { public int First { get; set; } }
            class ChildValue : Parent { public int Second { get; set; } }
            """, [new("QG011", "First", "Parent", "First"), new("QG015", "First", "Parent", "First"),
                  new("QG011", "Second", "ChildValue", "Second"), new("QG015", "Second", "ChildValue", "Second")],
            companion: "interface IModelBase : IAnemicModel<int> {} interface IRootBase : IAggregateRoot<int> {}");
        await Check("PartialAcrossFiles", """
            partial interface IRowRoot {}
            partial class RowValue { public int Total { get; set; } }
            """, [new("QG013", "IRowRoot", "IRowRoot"), new("QG015", "Total", "RowValue", "Total")],
            companion: "partial interface IRowRoot {} partial class RowValue : IValueObject {}");

        // QG006 checks syntax, not the setter's accessibility. QG011/015 inspect property symbols.
        await Check("RestrictedSetters", """
            class Row : IAnemicModel<int>, IValueObject {
                public int A { get; private set; }
                public int B { get; protected set; }
                public int C { get; internal set; }
                internal int D { get; set; }
                public int E { get; init; }
                public int F { get; }
                public int G => 0;
                public int Field = 0;
            }
            """, [new("QG006", "A"), new("QG006", "B"), new("QG006", "C")], Implementation);
        await Check("PropertyKinds", """
            record Row : IAnemicModel<int>, IValueObject {
                public static int Shared { get; set; }
                public int Units { private get; set; }
                public int this[int i] { get => i; set {} }
            }
            """, [new("QG006", "Shared"), new("QG011", "Shared", "Row", "Shared"), new("QG015", "Shared", "Row", "Shared"),
                  new("QG006", "Units"), new("QG011", "Units", "Row", "Units"), new("QG015", "Units", "Row", "Units"),
                  new("QG011", "this", "Row", "this[]"), new("QG015", "this", "Row", "this[]")], Implementation);
        await Check("IndependentMarkers", """
            class PlainAnemicModel { public int Plain { get; set; } }
            class Model : IAnemicModel<int> { public int ModelOnly { get; set; } }
            class Payload : IValueObject { public int ValueOnly { get; set; } }
            """, [new("QG011", "ModelOnly", "Model", "ModelOnly"), new("QG015", "ValueOnly", "Payload", "ValueOnly")]);
        await Check("ExplicitPublicSyntax", """
            interface IView { int Implicit { get; set; } public int Explicit { get; set; } }
            struct Point { public int X { get; set; } }
            """, [new("QG006", "Explicit"), new("QG006", "X")], Implementation);

        const string plain = "namespace App.Implementation { class Plain { public int Size { get; set; } } }";
        await Check("NestedPath", plain, [new("QG006", "Size")], "src/Implementation/Sub/Types.cs");
        await Check("WindowsPath", plain, [new("QG006", "Size")], @"src\Implementation\Types.cs");
        await Check("NamespaceOnly", plain, []);
        await Check("MissingLeadingSeparator", plain, [], "Implementation/Types.cs");
        await Check("LowercasePath", plain, [], "src/implementation/Types.cs");
        await Check("LongerSegment", plain, [], "src/Implementations/Types.cs");
        Console.WriteLine($"Domain types source OK: {runs} Roslyn compilations ({string.Join('/', Rules.Keys)}); {diagnostics} exact diagnostics");
    }
}
