using DigiTFactory.Libraries.CrossCutting.Resilience;
using DigiTFactory.Libraries.CrossCutting.Tests;
using Polly;
using Polly.Timeout;
using System.Reflection;
using Xunit;

// These six Facts are parameterless Task methods without fixtures. Invoke the original compiled
// bodies, not translated assertions. No VSTest, synchronization context or xUnit scheduling here.
if (args is ["--facts"])
{
    ThreadPool.GetMaxThreads(out var workers, out _);
    if (workers != 1) throw new InvalidOperationException("Expected exactly one worker for the serial baseline");
    var methods = typeof(ResiliencePoliciesTests).Assembly.GetTypes()
        .SelectMany(t => t.GetMethods(BindingFlags.DeclaredOnly | BindingFlags.Instance | BindingFlags.Public))
        .Where(m => m.GetCustomAttribute<FactAttribute>() != null)
        .OrderBy(m => m.DeclaringType!.FullName).ThenBy(m => m.Name).ToArray();
    if (methods.Length != 6) throw new InvalidOperationException("Expected exactly six Facts");
    foreach (var method in methods)
    {
        var type = method.DeclaringType!;
        var fact = method.GetCustomAttribute<FactAttribute>()!;
        if (fact.GetType() != typeof(FactAttribute) || fact.Skip != null || method.ReturnType != typeof(Task)
            || method.GetParameters().Length != 0 || type.GetInterfaces().Length != 0)
            throw new InvalidOperationException($"Unsupported test lifecycle: {method.Name}");
        var instance = Activator.CreateInstance(type)!;
        await (Task)method.Invoke(instance, null)!;
        Console.WriteLine($"ok fact {type.FullName}.{method.Name}");
    }
    return;
}
if (args is ["--http"])
{
    await HttpControls.Run();
    return;
}
if (args.Length != 0) throw new ArgumentException("Unexpected mode");

// Additional concurrent check, not a substitute for any of the six unmodified xUnit tests.
var pipeline = new ResiliencePipelineBuilder()
    .AddTimeout(ResiliencePolicies.Timeout(TimeSpan.FromMilliseconds(50)))
    .Build();
await Task.WhenAll(Enumerable.Range(0, 16).Select(_ => ObserveTimeout()));
Console.WriteLine("CrossCutting deadline OK: 16 concurrent waits cancelled, callback and operation both observed");

async Task ObserveTimeout()
{
    var callback = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
    var interrupted = false;
    CancellationTokenRegistration registration = default;
    try
    {
        try
        {
            await pipeline.ExecuteAsync(async token =>
            {
                // Keep the registration alive even if the cancelled delay resumes before its callback runs.
                registration = token.Register(() => callback.TrySetResult());
                try { await Task.Delay(System.Threading.Timeout.Infinite, token); }
                catch (OperationCanceledException ex) when (token.IsCancellationRequested && ex.CancellationToken == token)
                {
                    interrupted = true;
                    throw;
                }
            });
            throw new InvalidOperationException("Timeout did not reject the operation");
        }
        catch (TimeoutRejectedException)
        {
            if (!interrupted) throw new InvalidOperationException("Wait never observed its own cancellation");
            await callback.Task.WaitAsync(TimeSpan.FromSeconds(1));
        }
    }
    finally { registration.Dispose(); }
}
