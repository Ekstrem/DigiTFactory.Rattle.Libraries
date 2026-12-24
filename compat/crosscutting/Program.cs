using DigiTFactory.Libraries.CrossCutting.Resilience;
using Polly;
using Polly.Timeout;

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
