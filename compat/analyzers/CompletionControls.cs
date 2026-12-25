using System.Collections.Immutable;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.Diagnostics;
using Microsoft.CodeAnalysis.Text;

// Characterize the pinned syntax check, not the delivery behavior of a real provider.
internal static class CompletionControls
{
    private const string Api = """
        global using System;
        global using System.Threading;
        global using System.Threading.Tasks;
        class Aggregate { public void Change() {} }
        interface IAggregateProviderWithCompletion {
            Task<Aggregate> GetAggregateAsync(Guid id, CancellationToken ct);
            Task<Aggregate> GetAggregateAsync(Guid id, long version, CancellationToken ct);
            Task<(Aggregate Aggregate, Task Completion)> GetAggregateWithCompletionAsync(Guid id, CancellationToken ct);
        }
        """;

    public static async Task Verify(Assembly original)
    {
        const string assembly = "DigiTFactory.Libraries.Analyzers.DomainServices";
        const string help = "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/02-domainservices.md#qg-110";
        const string message = "Используй IAggregateProviderWithCompletion.GetAggregateWithCompletionAsync + await completion вместо GetAggregateAsync (QG-110): агрегат остаётся синхронным, а команда дожидается долговечной записи события в шину | QG: " + help;
        if (original.GetName().Name != assembly)
            throw new InvalidOperationException($"Expected {assembly}, got {original.FullName}");
        var type = original.GetType(assembly + ".AggregateCompletionAnalyzer", throwOnError: true)!;
        var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
        var rule = analyzer.SupportedDiagnostics.Single();
        if (rule.Id != "QG110" || rule.DefaultSeverity != DiagnosticSeverity.Warning || !rule.IsEnabledByDefault ||
            rule.Category != "DigiTFactory" || rule.Title.ToString() != "Команда не дожидается доставки события" ||
            rule.HelpLinkUri != help || rule.MessageFormat.ToString() != message)
            throw new InvalidOperationException("Unexpected AggregateCompletionAnalyzer descriptor");

        var analyzers = ImmutableArray.Create(analyzer);
        var references = new[] { typeof(object).Assembly, Assembly.Load("System.Runtime") }
            .Select(a => MetadataReference.CreateFromFile(a.Location)).ToArray();
        var api = CSharpSyntaxTree.ParseText(Api, path: "Api.cs");
        int runs = 0;
        async Task Check(string name, string source, string[] spans, string path = "Handler.cs")
        {
            var tree = CSharpSyntaxTree.ParseText(source, path: path);
            var compilation = CSharpCompilation.Create(name, [api, tree], references,
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            // Include compiler and analyzer failures; never filter to just the expected ID.
            var actual = (await compilation.WithAnalyzers(analyzers).GetAllDiagnosticsAsync())
                .OrderBy(d => d.Location.SourceSpan.Start).ToArray();
            if (actual.Length != spans.Length)
                throw new InvalidOperationException($"{name}: expected {spans.Length} diagnostics, got {actual.Length}: {string.Join("\n", actual.AsEnumerable())}");
            for (int i = 0; i < spans.Length; i++)
            {
                var span = spans[i];
                int start = source.IndexOf(span, StringComparison.Ordinal);
                if (start < 0 || start != source.LastIndexOf(span, StringComparison.Ordinal))
                    throw new InvalidOperationException($"{name}: missing or ambiguous span {span}");
                var d = actual[i];
                if (d.Id != "QG110" || d.Severity != DiagnosticSeverity.Warning || d.GetMessage() != message ||
                    d.Descriptor.HelpLinkUri != help || d.Location.SourceTree != tree ||
                    d.Location.SourceSpan != new TextSpan(start, span.Length) || d.AdditionalLocations.Count != 0)
                    throw new InvalidOperationException($"{name}: expected QG110 at {path}@{start}: {span}, got {d}");
            }
            runs++;
        }

        static string Handler(string body, string returns = "async Task") => $$"""
            class Handler {
                {{returns}} Handle(IAggregateProviderWithCompletion provider, Guid id, CancellationToken ct) {
                    {{body}}
                }
            }
            """;

        const string call = "provider.GetAggregateAsync(id, ct)";
        var awaited = Handler($"_ = await {call};");
        await Check("Awaited", awaited, [call]);
        await Check("Discarded", Handler($"_ = {call};", "void"), [call]);
        await Check("BothOverloads", Handler("""
            _ = await provider.GetAggregateAsync(id, 1, ct).ConfigureAwait(false);
            _ = await provider.GetAggregateAsync(id, ct);
            """), ["provider.GetAggregateAsync(id, 1, ct)", call]);

        // The analyzer does not inspect whether the returned completion is awaited.
        const string change = """
            var (aggregate, completion) = await provider.GetAggregateWithCompletionAsync(id, ct);
            aggregate.Change();
            """;
        await Check("CompletionAwaited", Handler(change + " await completion;"), []);
        await Check("CompletionNotAwaited", Handler(change), []);
        await Check("CompletionDiscarded", Handler("_ = await provider.GetAggregateWithCompletionAsync(id, ct);"), []);
        await Check("MixedCalls", Handler(change + $" await completion; _ = await {call};"), [call]);

        // Only a member-access invocation counts, regardless of type, arity or identifier spelling.
        await Check("MemberAccessOnly", """
            class Other {
                int GetAggregateAsync() => 0;
                int Run(Other p) => GetAggregateAsync() + (p?.GetAggregateAsync() ?? 0) + this.GetAggregateAsync();
            }
            """, ["this.GetAggregateAsync()"]);
        await Check("IdentifierValueText", """
            static class Other {
                static int GetAggregateAsync<T>() => 0;
                static int Run() => Other.@GetAggregateAsync<int>() + Other.\u0047etAggregateAsync<byte>();
            }
            """, ["Other.@GetAggregateAsync<int>()", @"Other.\u0047etAggregateAsync<byte>()"]);
        await Check("ExactCaseAndName", """
            class Other {
                int getAggregateAsync() => 0;
                int GetAggregateAsyncExtra() => 0;
                int Run() => this.getAggregateAsync() + this.GetAggregateAsyncExtra();
            }
            """, []);
        await Check("MethodGroup", Handler("""
            Func<Guid, CancellationToken, Task<Aggregate>> load = provider.GetAggregateAsync;
            _ = nameof(provider.GetAggregateAsync);
            _ = await load(id, ct);
            """), []);

        // The exclusion is a case-sensitive substring of the syntax tree path, not the assembly name.
        await Check("TestsFolder", awaited, [], "Tests/Handler.cs");
        await Check("TestsSubstring", awaited, [], "src/MyTestsHelper.cs");
        await Check("LowercasePath", awaited, [call], "tests/Handler.cs");
        await Check("UppercasePath", awaited, [call], "TESTS/Handler.cs");
        await Check("App.Tests", awaited, [call]);
        await Check("GeneratedHeader", "// <auto-generated />\n" + awaited, []);
        await Check("GeneratedFile", awaited, [], "Handler.g.cs");
        Console.WriteLine($"Completion source OK: {runs} Roslyn compilations (QG110); BCL Task and minimal provider API");
    }
}
