using System.Globalization;
using System.Runtime.Loader;
using System.Text.Json;
using Microsoft.CodeAnalysis.Diagnostics;

CultureInfo.CurrentUICulture = CultureInfo.InvariantCulture;
if (args.Length == 3 && args[1] == "--storage")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Storage.dll");
    await StorageControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file), Path.GetFullPath(args[2]));
    return;
}
if (args.Length == 2 && args[1] == "--testing")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Testing.dll");
    await TestingControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--resilience")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Resilience.dll");
    await ResilienceControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--completion")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.DomainServices.dll");
    await CompletionControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--services")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.DomainServices.dll");
    await ServicesControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--application")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Application.dll");
    await ApplicationControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--domain-types")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Domain.dll");
    await DomainTypeControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--factories")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Domain.dll");
    await FactoryControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
if (args.Length == 2 && args[1] == "--specifications")
{
    var file = Path.Combine(Path.GetFullPath(args[0]), "DigiTFactory.Libraries.Analyzers.Domain.dll");
    await SpecificationControls.Verify(AssemblyLoadContext.Default.LoadFromAssemblyPath(file));
    return;
}
var directory = Path.GetFullPath(args.Single());
var rows = new List<object>();
// DiagnosticHelpLinkTests uses the first seven assemblies. Inspect Api and Master too.
foreach (var layer in new[] { "Domain", "DomainServices", "Application", "Storage", "CrossCutting",
                              "Resilience", "Testing", "Api", "Master" })
{
    var file = Path.Combine(directory, $"DigiTFactory.Libraries.Analyzers.{layer}.dll");
    var assembly = AssemblyLoadContext.Default.LoadFromAssemblyPath(file);
    foreach (var type in assembly.GetTypes().Where(t => !t.IsAbstract && typeof(DiagnosticAnalyzer).IsAssignableFrom(t)))
    {
        var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(type)!;
        if (analyzer.SupportedDiagnostics.IsDefaultOrEmpty)
            throw new InvalidOperationException($"No diagnostics for {type.FullName}");
        foreach (var rule in analyzer.SupportedDiagnostics)
        {
            rows.Add(new {
                assembly = assembly.GetName().Name,
                analyzer = type.Name,
                id = rule.Id,
                severity = rule.DefaultSeverity.ToString(),
                uri = rule.HelpLinkUri,
                format = rule.MessageFormat.ToString(),
            });
        }
    }
}
Console.WriteLine(JsonSerializer.Serialize(rows));
