using System.Collections.Immutable;
using System.Reflection;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.Diagnostics;

// Characterization of the original analyzers, independent of the xUnit suite.
internal static class ResilienceControls
{
    // These APIs exercise name/shape checks only, not EF, DI or ASP.NET runtime behavior.
    private const string Stubs = """
        global using System;
        global using System.Net.Http;
        global using System.Threading;
        global using System.Threading.Tasks;
        class Db {
            public void UseNpgsql(string s, Action<Db> first = null, Action<Db> second = null) {}
            public void UseSqlServer(string s, Action<Db> options = null) {}
            public void UseSqlite(string s, Action<Db> options = null) {}
            public void UseOther(string s) {}
            public void EnableRetryOnFailure() {}
        }
        class Clients {
            public Clients AddHttpClient(string name) => this;
            public Clients AddHttpClient<T>() => this;
            public Clients Configure() => this;
            public Clients AddPolicyHandler() => this;
            public Clients AddResilienceHandler() => this;
            public Clients AddStandardResilienceHandler() => this;
            public void Pair(Clients a, Clients b) {}
        }
        class Web {
            public static Web CreateBuilder() => new Web();
            public void AddHealthChecks() {}
            public void MapHealthChecks(string path) {}
            public void UseHealthChecks(string path) {}
        }
        """;

    private static (DiagnosticSeverity Level, string Message) Rule(int id) => id switch
    {
        609 => (DiagnosticSeverity.Error, "Создавать HttpClient напрямую запрещено (исчерпание сокетов); используйте IHttpClientFactory/AddHttpClient (QG-609)"),
        610 => (DiagnosticSeverity.Error, "UseNpgsql/UseSqlServer должно настраивать EnableRetryOnFailure (QG-610)"),
        611 => (DiagnosticSeverity.Warning, "AddHttpClient должен добавлять политику отказоустойчивости (AddPolicyHandler/AddResilienceHandler); используйте AddResilientHttpClient из DigiTFactory.Libraries.CrossCutting (QG-611)"),
        612 => (DiagnosticSeverity.Error, "Синхронное ожидание асинхронной операции (.Result/.Wait()/.GetAwaiter().GetResult()) блокирует поток; используйте await (QG-612)"),
        613 => (DiagnosticSeverity.Warning, "Самописный цикл повторных попыток с Sleep/Delay запрещён — используй Polly (QG-613)"),
        614 => (DiagnosticSeverity.Warning, "ASP.NET-приложение должно регистрировать AddHealthChecks и мапить MapHealthChecks/UseHealthChecks (QG-614)"),
        _ => throw new ArgumentOutOfRangeException(nameof(id))
    };

    public static async Task Verify(Assembly original)
    {
        var analyzers = original.GetTypes().Where(t => !t.IsAbstract && typeof(DiagnosticAnalyzer).IsAssignableFrom(t))
            .Select(t => (DiagnosticAnalyzer)Activator.CreateInstance(t)!).ToImmutableArray();
        if (!analyzers.Select(a => a.SupportedDiagnostics.Single().Id).Order(StringComparer.Ordinal)
                .SequenceEqual(Enumerable.Range(609, 6).Select(n => $"QG{n}")))
            throw new InvalidOperationException("Expected six original analyzers for QG609-QG614");

        var references = new[] { typeof(object).Assembly, typeof(HttpClient).Assembly, Assembly.Load("System.Runtime") }
            .Select(a => MetadataReference.CreateFromFile(a.Location)).ToArray();
        var stubs = CSharpSyntaxTree.ParseText(Stubs, path: "Stubs.cs");
        int runs = 0;
        async Task Check(string name, int id, string[] files, params string[] spans)
        {
            var trees = files.Select((s, i) => CSharpSyntaxTree.ParseText(s, path: $"Probe{i}.cs")).ToArray();
            var compilation = CSharpCompilation.Create(name, trees.Prepend(stubs), references,
                new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));
            var errors = compilation.GetDiagnostics().Where(d => d.Severity >= DiagnosticSeverity.Warning).ToList();
            if (errors.Count != 0) throw new InvalidOperationException($"{name}: {string.Join("\n", errors)}");

            const string docs = "https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/07-crosscutting.md#qg-";
            var (level, message) = Rule(id);
            var expected = spans.Select(span =>
            {
                // Require a unique occurrence so even a same-text diagnostic at the wrong site fails.
                var tree = trees.Single(t => t.ToString().Contains(span, StringComparison.Ordinal));
                var source = tree.ToString();
                var start = source.IndexOf(span, StringComparison.Ordinal);
                if (start != source.LastIndexOf(span, StringComparison.Ordinal))
                    throw new InvalidOperationException($"{name}: ambiguous span {span}");
                return $"QG{id}:{level}:{tree.FilePath}@{start}:{span}:{message} | QG: {docs}{id}";
            }).Order(StringComparer.Ordinal).ToArray();
            var actual = (await compilation.WithAnalyzers(analyzers).GetAnalyzerDiagnosticsAsync()).Select(d =>
            {
                var loc = d.Location;
                var site = loc.SourceTree is { } tree
                    ? $"{tree.FilePath}@{loc.SourceSpan.Start}:{tree.GetText().ToString(loc.SourceSpan)}" : "none";
                return $"{d.Id}:{d.Severity}:{site}:{d.GetMessage()}";
            }).Order(StringComparer.Ordinal).ToArray();
            if (!actual.SequenceEqual(expected))
                throw new InvalidOperationException($"{name}: {string.Join("\n", actual)} != {string.Join("\n", expected)}");
            runs++;
        }

        static string Method(string body, string parameters = "") =>
            $"class Probe {{ void Run({parameters}) {{ {body} }} }}";

        await Check("ExplicitClients", 609, [Method("""
            _ = new HttpClient();
            _ = new System.Net.Http.HttpClient(handler);
            """, "HttpMessageHandler handler")], "new HttpClient()", "new System.Net.Http.HttpClient(handler)");
        await Check("ImplicitAndAlias", 609, ["using Client = System.Net.Http.HttpClient; " +
            Method("HttpClient c = new(); _ = new Client(); _ = new HttpClientHandler();")]);

        await Check("MissingRetry", 610, [Method("""
            db.UseNpgsql("pg");
            db.UseSqlServer("sql", o => {});
            db.UseSqlite("file");
            Action<Db> retry = o => o.EnableRetryOnFailure();
            db.UseNpgsql("delegate", retry);
            """, "Db db")], "db.UseNpgsql(\"pg\")", "db.UseSqlServer(\"sql\", o => {})", "db.UseSqlite(\"file\")",
            "db.UseNpgsql(\"delegate\", retry)");
        await Check("FirstLambdaOnly", 610, [Method("""
            db.UseNpgsql("second", a => {}, b => b.EnableRetryOnFailure());
            db.UseNpgsql("first", a => a.EnableRetryOnFailure(), b => {});
            """, "Db db")], "db.UseNpgsql(\"second\", a => {}, b => b.EnableRetryOnFailure())");
        await Check("RetryPresent", 610, [Method("""
            db.UseNpgsql("pg", o => o.EnableRetryOnFailure());
            db.UseSqlServer("sql", o => { db.EnableRetryOnFailure(); });
            db.UseSqlite("file", o => o.EnableRetryOnFailure());
            db.UseOther("other");
            """, "Db db")]);

        await Check("MissingPolicy", 611, [Method("""
            c.AddHttpClient("bare");
            c.AddHttpClient<Probe>().Configure();
            c.AddHttpClient("standard").AddStandardResilienceHandler();
            var split = c.AddHttpClient("later");
            split.AddPolicyHandler();
            """, "Clients c")], "c.AddHttpClient(\"bare\")", "c.AddHttpClient<Probe>()", "c.AddHttpClient(\"standard\")",
            "c.AddHttpClient(\"later\")");
        await Check("ChainedPolicies", 611, [Method("""
            c.AddHttpClient("one").Configure().AddPolicyHandler();
            c.AddHttpClient<Probe>().AddResilienceHandler().Configure();
            """, "Clients c")]);
        // The entire outermost invocation is searched, including unrelated sibling arguments.
        await Check("OuterInvocation", 611, [Method("""
            c.Pair(c.AddHttpClient("sibling").Configure(), c.AddPolicyHandler());
            c.Pair(c.AddHttpClient("missing").Configure(), c.Configure());
            c.AddPolicyHandler().AddHttpClient("before");
            """, "Clients c")], "c.AddHttpClient(\"missing\")");

        await Check("BlockingCalls", 612, [Method("""
            _ = t.Result;
            _ = v.Result;
            t.Wait();
            _ = t.GetAwaiter().GetResult();
            Task.CompletedTask.GetAwaiter().GetResult();
            """, "Task<int> t, ValueTask<int> v")], "t.Result", "v.Result", "t.Wait()", "t.GetAwaiter().GetResult()",
            "Task.CompletedTask.GetAwaiter().GetResult()");
        await Check("NonTaskAwaiters", 612, ["""
            class Ordinary {
                public int Result => 1;
                public void Wait() {}
                public void GetResult() {}
                async Task Run(Task<int> t, ValueTask<int> v) {
                    _ = this.Result; this.Wait(); this.GetResult();
                    _ = v.GetAwaiter().GetResult();
                    _ = t.ConfigureAwait(false).GetAwaiter().GetResult();
                    await t; await v;
                }
            }
            """]);

        await Check("LoopKinds", 613, [Method("""
            while (again) Thread.Sleep(1);
            for (int i = 0; i < 2; i++) { _ = Task.Delay(i); }
            do { Thread.Sleep(2); } while (again);
            """, "bool again")], "while (again) Thread.Sleep(1);", "for (int i = 0; i < 2; i++) { _ = Task.Delay(i); }",
            "do { Thread.Sleep(2); } while (again);");
        const string inner = "while (again) { _ = Task.Delay(1); Thread.Sleep(1); }";
        const string outer = "for (;;) { " + inner + " }";
        await Check("NestedLoops", 613, [Method(outer, "bool again")], outer, inner);
        await Check("OutsideAndForeach", 613, ["using static System.Threading.Thread; " + Method("""
            Thread.Sleep(1);
            foreach (var i in new[] { 1, 2 }) { _ = Task.Delay(i); }
            while (again) Sleep(1);
            for (int i = 0; i < 2; i++) Thread.Yield();
            """, "bool again")]);

        const string builder = "class Start { Web Build() => Web.CreateBuilder(); }";
        const string add = "class Register { void Add(Web w) => w.AddHealthChecks(); }";
        const string map = "class Endpoints { void Map(Web w) => w.MapHealthChecks(\"/other\"); }";
        const string use = "class Middleware { void Use(Web w) => w.UseHealthChecks(\"/hc\"); }";
        await Check("MissingBoth", 614, [builder], "Web.CreateBuilder()");
        await Check("MissingEndpoint", 614, [add, builder], "Web.CreateBuilder()");
        await Check("MissingRegistration", 614, [builder, map], "Web.CreateBuilder()");
        await Check("MappedAcrossFiles", 614, [add, builder, map]);
        await Check("MiddlewareAcrossFiles", 614, [builder, use, add]);
        await Check("NoBuilder", 614, [add]);

        await Check("Generated", 614, ["// <auto-generated />\n" + Method("""
            _ = new HttpClient(); db.UseSqlite("file"); c.AddHttpClient("bare");
            t.Wait(); while (again) Thread.Sleep(1); Web.CreateBuilder();
            """, "Db db, Clients c, Task t, bool again")]);
        Console.WriteLine($"Resilience source OK: {runs} Roslyn compilations (QG609-QG614); BCL HttpClient/Task/ValueTask; syntax stubs for EF, AddHttpClient and health checks");
    }
}
