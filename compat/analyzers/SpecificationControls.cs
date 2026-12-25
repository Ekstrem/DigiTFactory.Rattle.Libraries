using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;

// Run both symbol rules and the class syntax rule from the original DLL on every compilation.
internal static class SpecificationControls
{
    private const string AssemblyName = "DigiTFactory.Libraries.Analyzers.Domain";
    // Empty markers keep missing/ill-shaped result properties legal C#; the generic contract requires a getter.
    private const string Contracts = """
        enum Result { Success, WithWarnings, Exception, Unknown }
        interface IBusinessOperationSpecification {}
        interface IBusinessOperationValidator : IBusinessOperationSpecification {}
        interface IBusinessOperationAssertion : IBusinessOperationSpecification {}
        interface IBusinessOperationSpecification<T, U> { Result DomainResult { get; } }
        interface IBusinessOperationValidator<T, U> : IBusinessOperationSpecification<T, U> {}
        interface IBusinessOperationAssertion<T, U> : IBusinessOperationSpecification<T, U> {}
        namespace DigiTFactory.Libraries.SeedWorks.TacticalPatterns { public interface IValueObject {} }
        class Input : DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IValueObject {}
        """;

    private sealed record Rule(string Analyzer, string Title, string Message);
    private static readonly Dictionary<string, Rule> Rules = new()
    {
        ["QG016"] = new("ValidatorInterfaceAnalyzer", "Инвариант через framework-интерфейс",
            "Тип '{0}' (имя *Validator/*Assertion) должен реализовать IBusinessOperationValidator/IBusinessOperationAssertion/IBusinessOperationSpecification"),
        ["QG018"] = new("SpecificationDomainResultAnalyzer", "Явный бизнес-результат спецификации",
            "Спецификация '{0}' должна явно объявлять DomainResult = Exception или WithWarnings; Success и неявный результат запрещены, а Validator/Assertion определяют стадию проверки, а не тяжесть результата"),
        ["QG024"] = new("PureSpecificationAnalyzer", "Чистая доменная спецификация",
            "Спецификация '{0}' нарушает чистоту доменного слоя: {1}; инфраструктура запрещена, а input-aware command validator может иметь конструктор только с IValueObject-параметрами и readonly VO-полями"),
    };

    private static string Help(string id) =>
        "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/01-domain.md#qg-" + id[2..];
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

    private sealed record Hit(string Id, string Type, string? Detail = null, bool InPart = false);
    // Reasons are supplied in the exact expected order, including tests for sorting and deduplication.
    private static Hit Impure(string type, params string[] reasons) => new("QG024", type, string.Join("; ", reasons));
    private const string Constructor = "параметризованный конструктор без доказанного IValueObject-входа команды";
    private static string Field(string name) => $"состояние в поле '{name}'";
    private static string Setter(string name) => $"изменяемое свойство '{name}'";
    private static string Dependency(string ns) => $"зависимость от '{ns}'";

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

        var contracts = CSharpSyntaxTree.ParseText(Contracts, path: "Contracts.cs");
        var core = MetadataReference.CreateFromFile(typeof(object).Assembly.Location);
        int runs = 0, diagnostics = 0;
        async Task Check(string name, string source, Hit[] expected, string path = "Specification.cs",
                         string? part = null, string partPath = "Part.cs")
        {
            var trees = new List<SyntaxTree> { contracts, CSharpSyntaxTree.ParseText(source, path: path) };
            if (part != null) trees.Add(CSharpSyntaxTree.ParseText(part, path: partPath));
            var compilation = CSharpCompilation.Create(name, trees, [core],
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            // No filtering: compiler diagnostics, analyzer exceptions and extra reports all fail the control.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => trees.IndexOf(d.Location.SourceTree!)).ThenBy(d => d.Location.SourceSpan.Start)
                .ThenBy(d => d.Id, StringComparer.Ordinal).ToArray();
            if (actual.Length != expected.Length)
                throw new InvalidOperationException($"{name}: expected {expected.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            for (int i = 0; i < expected.Length; i++)
            {
                var (id, type, detail, inPart) = expected[i];
                var tree = trees[inPart ? 2 : 1];
                var span = tree.GetRoot().DescendantNodes().OfType<TypeDeclarationSyntax>()
                    .Single(t => t.Identifier.ValueText == type).Identifier.Span;
                var message = string.Format(CultureInfo.InvariantCulture, Format(id), type, detail);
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
            class @BareValidator { public System.IO.Stream Data { get; set; } }
            class @BadAssertion : IBusinessOperationAssertion<int, int> {
                public Result DomainResult => Result.Success;
                public int @event { get; init; }
            }
            """;
        await Check("AllThree", violations, [new("QG016", "BareValidator"), new("QG018", "BadAssertion"),
            Impure("BadAssertion", Setter("event"))]);
        await Check("GeneratedHeader", "// <auto-generated />\n" + violations, []);
        await Check("GeneratedFile", violations, [], "Specification.g.cs");

        // QG016 is suffix-based, including abstract, static and record classes. Stages need not match names.
        await Check("ExactSuffix", """
            abstract class Validator<T> {} static class Assertion {}
            class Holder { class NestedValidat\u006Fr {} }
            record UnmarkedAssertion;
            """, [new("QG016", "Validator"), new("QG016", "Assertion"), new("QG016", "NestedValidator"),
                  new("QG016", "UnmarkedAssertion")]);
        await Check("NonTargets", """
            class UnmarkedSpecification {} class Ordervalidator {} class Orderassertion {}
            class ValidatorExtra {} class Assertions {}
            interface IOrderValidator : IBusinessOperationValidator {}
            struct OrderAssertion : IBusinessOperationAssertion { public int N { get; set; } }
            record struct SnapshotValidator(int N) : IBusinessOperationSpecification;
            abstract class BaseValidator : IBusinessOperationValidator { public int N { get; set; } }
            """, []);
        await Check("ReversedNamesAndResults", """
            class CommandAssertion : IBusinessOperationValidator<int, int> {
                public CommandAssertion(Input input) => Value = input;
                public readonly Input Value;
                public Result DomainResult => Result.Exception;
            }
            class StateValidator : IBusinessOperationAssertion<int, int> {
                public Result DomainResult { get => Result.WithWarnings; }
            }
            class RuleAssertion : IBusinessOperationSpecification { public Result DomainResult { get { return Result.Exception; } } }
            class RuleValidator : IBusinessOperationSpecification { public Result DomainResult => Result.WithWarnings; }
            """, []);
        await Check("UnrelatedContracts", """
            interface IValidator {} interface IBusinessOperationAssertions {}
            class UnrelatedValidator : IValidator { public int Value { get; set; } }
            class SimilarAssertion : IBusinessOperationAssertions {}
            namespace Local { using IBusinessOperationValidator = IValidator; class AliasValidator : IBusinessOperationValidator {} }
            namespace Other { class IBusinessOperationAssertion {} class DerivedAssertion : IBusinessOperationAssertion {} }
            """, [new("QG016", "UnrelatedValidator"), new("QG016", "SimilarAssertion"),
                  new("QG016", "AliasValidator"), new("QG016", "IBusinessOperationAssertion"), new("QG016", "DerivedAssertion")]);
        await Check("ForeignMarkers", """
            namespace Other {
                interface IBusinessOperationValidator<T> {} interface IBusinessOperationAssertion<T> {}
                interface IBusinessOperationSpecification<A, B, C> {}
            }
            interface IStage : Other.IBusinessOperationValidator<int> {}
            class ForeignAssertion : IStage { public ForeignAssertion(Input input) {} }
            class ForeignValidator : Other.IBusinessOperationAssertion<int> { public ForeignValidator(Input input) {} }
            class Neutral : Other.IBusinessOperationSpecification<int, int, int> { public int Count = 0; }
            """, [new("QG018", "ForeignAssertion"), new("QG018", "ForeignValidator"), Impure("ForeignValidator", Constructor),
                  new("QG018", "Neutral"), Impure("Neutral", Field("Count"))]);
        await Check("InheritedMarkerNotMembers", """
            abstract class Parent : IBusinessOperationValidator<int, int> {
                public virtual Result DomainResult => Result.Exception;
                public System.IO.Stream Service { get; set; }
            }
            class InheritedValidator : Parent {}
            class OverriddenAssertion : Parent { public override Result DomainResult => Result.WithWarnings; }
            """, [new("QG018", "InheritedValidator")]);

        // QG018 reads the first matching member access, not the constant value or the property's type.
        await Check("ExplicitInterface", """
            class Explicit : IBusinessOperationValidator<int, int> {
                Result IBusinessOperationSpecification<int, int>.DomainResult => Result.Exception;
            }
            class ExplicitSuccess : IBusinessOperationAssertion<int, int> {
                Result IBusinessOperationSpecification<int, int>.DomainResult { get { return Result.Success; } }
            }
            """, [new("QG018", "ExplicitSuccess")]);
        await Check("PropertyRequired", """
            class Missing : IBusinessOperationSpecification {}
            class WrongCase : IBusinessOperationValidator { public Result domainResult => Result.Exception; }
            class Method : IBusinessOperationAssertion { public Result DomainResult() => Result.WithWarnings; }
            class Constant : IBusinessOperationValidator { public const Result DomainResult = Result.Exception; }
            class Initialized : IBusinessOperationValidator { public Result DomainResult { get; } = Result.WithWarnings; }
            class InitOnly : IBusinessOperationAssertion { public Result DomainResult { get; init; } = Result.Exception; }
            """, [new("QG018", "Missing"), new("QG018", "WrongCase"), new("QG018", "Method"), new("QG018", "Constant"),
                  new("QG018", "Initialized"), new("QG018", "InitOnly"), Impure("InitOnly", Setter("DomainResult"))]);
        await Check("ImplicitResults", """
            using static Result;
            class Imported : IBusinessOperationValidator { public Result DomainResult => WithWarnings; }
            class Defaulted : IBusinessOperationAssertion { public Result DomainResult => default; }
            class Numeric : IBusinessOperationSpecification { public Result DomainResult => (Result)2; }
            class Unknown : IBusinessOperationValidator { public Result DomainResult => Result.Unknown; }
            class Indirect : IBusinessOperationAssertion {
                public Result DomainResult { get { var r = Result.Exception; return r; } }
            }
            """, [new("QG018", "Imported"), new("QG018", "Defaulted"), new("QG018", "Numeric"),
                  new("QG018", "Unknown"), new("QG018", "Indirect")]);
        await Check("FirstAccess", """
            static class Fake { public static int Exception() => 0; }
            class Unrelated : IBusinessOperationSpecification { private static int DomainResult => Fake.Exception(); }
            class WarningFirst : IBusinessOperationValidator {
                public Result DomainResult => GetHashCode() > 0 ? Result.WithWarnings : Result.Success;
            }
            class SuccessFirst : IBusinessOperationAssertion {
                public Result DomainResult => GetHashCode() > 0 ? Result.Success : Result.Exception;
            }
            """, [new("QG018", "SuccessFirst")]);
        await Check("OnlyTopLevelReturn", """
            class Direct : IBusinessOperationAssertion {
                public Result DomainResult { get { if (GetHashCode() > 0) return Result.Success; return Result.Exception; } }
            }
            class Nested : IBusinessOperationValidator {
                public Result DomainResult { get { if (GetHashCode() > 0) return Result.Exception; else return Result.WithWarnings; } }
            }
            """, [new("QG018", "Nested")]);

        // Only a validator without the assertion marker can keep readonly VO inputs.
        await Check("ValueObjectInputs", """
            using VO = DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IValueObject;
            interface IInput : VO {}
            readonly record struct Count(int N) : IInput;
            class Derived : Input { public int Mutable { get; set; } }
            class Command : IBusinessOperationValidator {
                public readonly VO Raw;
                public readonly Count Amount;
                public static readonly Derived Shared = new();
                private Command(VO raw, Count amount, Derived other) { Raw = raw; Amount = amount; }
                public Result DomainResult => Result.Exception;
            }
            class Captured : IBusinessOperationValidator {
                public Captured(Input input) => Current = input;
                public Input Current { get; }
                public Result DomainResult => Result.WithWarnings;
            }
            """, []);
        await Check("OtherStages", """
            class StateValidator : IBusinessOperationAssertion {
                public readonly Input Value;
                public StateValidator(Input input) => Value = input;
                public Result DomainResult => Result.Exception;
            }
            class Both : IBusinessOperationValidator, IBusinessOperationAssertion {
                public readonly Input Value;
                public Both(Input input) => Value = input;
                public Result DomainResult => Result.WithWarnings;
            }
            class General : IBusinessOperationSpecification {
                public readonly Input Value;
                public General(Input input) => Value = input;
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("StateValidator", Constructor, Field("Value")), Impure("Both", Constructor, Field("Value")),
                  Impure("General", Constructor, Field("Value"))]);
        await Check("ForeignValueObjects", """
            namespace Other { interface IValueObject {} class Input : IValueObject {} }
            class Foreign : IBusinessOperationValidator {
                public readonly Other.Input Value;
                public Foreign(Other.Input value) => Value = value;
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("Foreign", Constructor, Field("Value"))]);
        await Check("NotNamedValueObjects", """
            class Constrained<T> : IBusinessOperationValidator where T : DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IValueObject {
                public readonly T Value;
                public Constrained(T input) => Value = input;
                public Result DomainResult => Result.Exception;
            }
            class ArrayInput : IBusinessOperationValidator {
                public readonly Input[] Items;
                public ArrayInput(params Input[] items) => Items = items;
                public Result DomainResult => Result.WithWarnings;
            }
            """, [Impure("Constrained", Constructor, Field("Value")), Impure("ArrayInput", Constructor, Field("Items"))]);
        await Check("MixedAndOverloaded", """
            class Mixed : IBusinessOperationValidator {
                public Mixed() {} public Mixed(Input value) {} private Mixed(Input value, int limit) {}
                public Result DomainResult => Result.Exception;
            }
            class Repeated : IBusinessOperationValidator {
                private Repeated(string text) {} public Repeated(int limit = 0) {}
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("Mixed", Constructor), Impure("Repeated", Constructor)]);
        await Check("NoExplicitState", """
            class Stateless : IBusinessOperationAssertion {
                public const int Limit = 5;
                static Stateless() {} private Stateless() {}
                public Input Current { get; } = new();
                public int Size => Limit;
                public Result DomainResult => Result.WithWarnings;
            }
            """, []);
        await Check("StoredState", """
            class Stateful : IBusinessOperationValidator {
                public Input Mutable = new();
                public static readonly int Limit = 5;
                public readonly string Code = "test";
                public static int Shared { get; set; }
                public int Count { get; private set; }
                public int this[int index] { get => index; set {} }
                public Result DomainResult { get => Result.Exception; init {} }
            }
            """, [Impure("Stateful", Setter("Count"), Setter("DomainResult"), Setter("Shared"), Setter("this[]"),
                Field("Code"), Field("Limit"), Field("Mutable"))]);

        // Semantic references are collected per declaration, including initializers and nested code.
        await Check("AllReasons", """
            namespace Microsoft.EntityFrameworkCore { class DbContext {} }
            class Injected : IBusinessOperationAssertion {
                public readonly Microsoft.EntityFrameworkCore.DbContext Db;
                public Injected(Microsoft.EntityFrameworkCore.DbContext db) => Db = db;
                public string Text { get; private set; } = System.IO.File.ReadAllText("data");
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("Injected", Dependency("Microsoft.EntityFrameworkCore"), Dependency("System.IO"),
                Setter("Text"), Constructor, Field("Db"))]);
        await Check("References", """
            using Reader = System.IO.StreamReader;
            class Alias : IBusinessOperationValidator {
                public Reader Read() => null;
                public Result DomainResult => Result.Exception;
            }
            class NestedCode : IBusinessOperationAssertion {
                class Helper { public string Name => nameof(System.IO.File); }
                public Result DomainResult => Result.Exception;
            }
            class TextOnly : IBusinessOperationValidator {
                public string Name => "System.IO.File";
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("Alias", Dependency("System.IO")), Impure("NestedCode", Dependency("System.IO"))]);
        foreach (var root in new[] { "Autofac", "Confluent", "Dapper", "Grpc", "MediatR", "Microsoft.AspNetCore",
                     "Microsoft.CodeAnalysis", "Microsoft.EntityFrameworkCore", "Microsoft.Extensions", "MongoDB", "Npgsql",
                     "Polly", "ScyllaDB", "StackExchange", "System.Data", "System.IO", "System.Net" })
        {
            await Check("Namespace_" + root, $$"""
                using Child = {{root}}.Client.Service;
                namespace {{root}} { class Service {} }
                namespace {{root}}.Client { class Service {} }
                namespace {{root}}Extra { class Service {} }
                class Exact : IBusinessOperationValidator {
                    public {{root}}.Service Current => null;
                    public Result DomainResult => Result.Exception;
                }
                class Descendant : IBusinessOperationValidator {
                    public Child Current => null;
                    public Result DomainResult => Result.Exception;
                }
                class Similar : IBusinessOperationValidator {
                    public {{root}}Extra.Service Current => null;
                    public Result DomainResult => Result.Exception;
                }
                """, [Impure("Exact", Dependency(root)), Impure("Descendant", Dependency(root + ".Client"))]);
        }
        await Check("LayerSubstrings", """
            namespace App.ApplicationCore { class A {} } namespace App.Infrastructure { class B {} }
            namespace App.Storage { class C {} } namespace App.DomainServices { class D {} } namespace App.ApiV2 { class E {} }
            namespace Application { class F {} } namespace App.api { class G {} }
            class Services : IBusinessOperationSpecification {
                public void Run(App.ApplicationCore.A a, App.Infrastructure.B b, App.Storage.C c, App.DomainServices.D d, App.ApiV2.E e) {}
                public Result DomainResult => Result.Exception;
            }
            class NearMiss : IBusinessOperationSpecification {
                public void Run(Application.F f, App.api.G g) {}
                public Result DomainResult => Result.Exception;
            }
            """, [Impure("Services", Dependency("App.ApiV2"), Dependency("App.ApplicationCore"), Dependency("App.DomainServices"),
                Dependency("App.Infrastructure"), Dependency("App.Storage"))]);

        // QG024 visits class declarations, not record declarations; partials share members but not syntax references.
        await Check("RecordClasses", """
            record MissingValidator(int Count) : IBusinessOperationValidator;
            record StatefulAssertion(int Id) : IBusinessOperationAssertion {
                public System.IO.Stream Data { get; set; }
                public Result DomainResult => Result.Exception;
            }
            """, [new("QG018", "MissingValidator")]);
        await Check("PartialLocations", "partial class SplitValidator { public int Count { get; set; } }",
            [new("QG018", "SplitValidator"), Impure("SplitValidator", Setter("Count")),
             Impure("SplitValidator", Dependency("System.IO"), Setter("Count")) with { InPart = true }], part: """
            partial class SplitValidator : IBusinessOperationValidator {
                public Result DomainResult => Result.Success;
                public System.IO.Stream Data => null;
            }
            """);
        await Check("GeneratedMembers", "partial class SplitAssertion : IBusinessOperationAssertion {}",
            [Impure("SplitAssertion", Setter("Data"))], part: """
            partial class SplitAssertion {
                public Result DomainResult => Result.Exception;
                public System.IO.Stream Data { get; set; }
            }
            """, partPath: "Part.g.cs");
        if (runs != 44 || diagnostics != 85)
            throw new InvalidOperationException($"Specification inventory changed: {runs} compilations, {diagnostics} diagnostics");
        Console.WriteLine($"Specifications source OK: {runs} Roslyn compilations ({string.Join('/', Rules.Keys)}); {diagnostics} exact diagnostics");
    }
}
