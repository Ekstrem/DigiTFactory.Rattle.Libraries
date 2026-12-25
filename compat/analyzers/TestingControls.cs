using System.Collections.Immutable;
using System.Reflection;
using DigiTFactory.Libraries.Testing;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.Diagnostics;

// These characterize the pinned implementation, independently of the 105 xUnit cases.
internal static class TestingControls
{
    private interface IBusinessOperationProbe { }
    private sealed class Positive : IBusinessOperationProbe { }
    private abstract class NotConcrete : IBusinessOperationProbe { }
    private sealed class AggregateResult<T> { }
    private sealed class Aggregate
    {
        public AggregateResult<int> Record() => new();
        public static AggregateResult<int> IgnoredStatic() => new();
        public int Count() => 0;
    }
    private sealed class TestNames
    {
        public void Record_When_Positive() { }
        public void NotRecorded_NotPositive_Either() { }
        public void record_when_positive() { }
    }

    private static void CheckReflection()
    {
        var here = typeof(TestingControls).Assembly;
        Func<MethodInfo, bool> Named(string name) => m => m.DeclaringType == typeof(TestNames) && m.Name == name;
        foreach (var name in new[] { "Record_When_Positive", "NotRecorded_NotPositive_Either" })
        {
            // Deliberately show the substring false positive of the original implementation.
            AggregateCoverage.Verify<Aggregate>(here, Named(name));
            AggregateCoverage.VerifyInvariants(here, here, Named(name));
        }
        static void Missing(Action action, string expected)
        {
            try { action(); }
            catch (InvalidOperationException ex) when (ex.Message.EndsWith(": " + expected, StringComparison.Ordinal)) { return; }
            throw new InvalidOperationException("Did not reject missing coverage of " + expected);
        }
        Missing(() => AggregateCoverage.Verify<Aggregate>(here, Named("record_when_positive")), "Record");
        Missing(() => AggregateCoverage.VerifyInvariants(here, here, Named("record_when_positive")), "Positive");
    }

    public static async Task Verify(Assembly original)
    {
        DiagnosticAnalyzer Analyzer(string name) => (DiagnosticAnalyzer)Activator.CreateInstance(
            original.GetTypes().Single(t => t.Name == name))!;
        var analyzers = ImmutableArray.Create(Analyzer("TestNamingAnalyzer"), Analyzer("AggregateCoveragePresenceAnalyzer"));
        const string definitions = """
            global using X;
            namespace X { public class Fact : System.Attribute {} public class Theory : System.Attribute {} }
            public static class AggregateCoverage {
                public static void Verify<T>() {} public static void Verify() {} public static void VerifyInvariants() {}
            }
            """;
        const string first = "class A { void Run() { AggregateCoverage.Verify<int>(); } }";
        const string second = "class B { void Run() { AggregateCoverage.VerifyInvariants(); } }";
        const string naming = """
            class Tests {
                [Fact] public void Plain() {}
                [X.Theory] public void double_value() {}
                [Theory] public void two__() {}
                [X.Fact] public void double_zero_returns_zero() {}
                public void Helper() {}
            }
            """;
        async Task Check(string project, string[] snippets, params string[] expected)
        {
            var trees = snippets.Prepend(definitions).Select((s, i) => CSharpSyntaxTree.ParseText(s, path: $"Probe{i}.cs"));
            var compilation = CSharpCompilation.Create(project, trees,
                new[] { MetadataReference.CreateFromFile(typeof(object).Assembly.Location) },
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            var errors = compilation.GetDiagnostics().Where(d => d.Severity == DiagnosticSeverity.Error).ToList();
            if (errors.Count != 0) throw new InvalidOperationException(string.Join("\n", errors));
            var actual = (await compilation.WithAnalyzers(analyzers).GetAnalyzerDiagnosticsAsync()).Select(d =>
                $"{d.Id}:{d.Severity}:" + (d.Location == Location.None ? "none" :
                    d.Location.SourceTree!.GetText().ToString(d.Location.SourceSpan))).Order(StringComparer.Ordinal);
            if (!actual.SequenceEqual(expected.Order(StringComparer.Ordinal)))
                throw new InvalidOperationException($"{project}: {string.Join(", ", actual)} != {string.Join(", ", expected)}");
        }
        const string owner = "Fixture.Domain.Tests", missing = "QG702:Error:none";
        await Check(owner, new[] { first, second, naming }, "QG701:Warning:Plain", "QG701:Warning:double_value");
        await Check(owner, new[] { first }, missing);
        await Check(owner, new[] { second }, missing);
        await Check(owner, Array.Empty<string>(), missing);
        await Check(owner, new[] { first.Replace("<int>", ""), second });
        await Check("Fixture.domain.tests", new[] { first });
        await Check("Fixture.IntegrationTests", new[] { "// <auto-generated />\n" + naming });
        CheckReflection();
        Console.WriteLine("Testing source OK: 7 Roslyn compilations (QG701/QG702); 6 AggregateCoverage assertions including substring false positives");
    }
}
