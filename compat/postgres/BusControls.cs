using System.Collections.Concurrent;
using DigiTFactory.Libraries.EventBus.InMemory;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;

// Source behavior probes, separate from the three original xUnit cases. No store or network.
static class BusControls
{
    static readonly TimeSpan Limit = TimeSpan.FromSeconds(5);
    sealed class Context : IBoundedContext { }
    static class Other { public sealed class Context : IBoundedContext { } }

    static DomainEvent<C> NewEvent<C>() where C : IBoundedContext => new(
        Guid.NewGuid(), 42, CommandToAggregate.Commit(Guid.NewGuid(), "probe", "test"),
        new Dictionary<string, IValueObject>(), BoundedContext<C>.GetInfo(), DomainOperationResultEnum.Success, "");

    static InMemoryEventBus NewBus() => new(NullLogger<InMemoryEventBus>.Instance);

    static void Check(bool condition, string message)
    {
        if (!condition) throw new InvalidDataException(message);
    }

    static void Expect(IEnumerable<string> calls, params string[] expected)
    {
        var actual = calls.ToArray();
        Check(actual.SequenceEqual(expected), $"Expected [{string.Join(",", expected)}], got [{string.Join(",", actual)}]");
    }

    class Observer<C>(Action<IDomainEvent<C>> next) : IDomainEventHandler<C>, IObserver<IDomainEvent<C>>
        where C : IBoundedContext
    {
        public void OnNext(IDomainEvent<C> value) => next(value);
        public void OnError(Exception error) => throw new InvalidDataException("Unexpected OnError", error);
        public void OnCompleted() => throw new InvalidDataException("Unexpected OnCompleted");
    }

    sealed class Durable(Func<IDomainEvent<Context>, Task> save) : IAsyncDomainEventHandler<Context>
    {
        public Task HandleAsync(IDomainEvent<Context> domainEvent) => save(domainEvent);
    }

    sealed class Both(Action<string> record) : Observer<Context>(_ => record("both.sync")), IAsyncDomainEventHandler<Context>
    {
        public Task HandleAsync(IDomainEvent<Context> domainEvent)
        {
            record("both.async");
            return Task.CompletedTask;
        }
    }

    sealed class Errors : ILogger<InMemoryEventBus>
    {
        public readonly List<Exception?> Seen = new();
        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;
        public bool IsEnabled(LogLevel level) => level == LogLevel.Error;
        public void Log<TState>(LogLevel level, EventId id, TState state, Exception? error, Func<TState, Exception?, string> format)
        {
            if (level == LogLevel.Error) Seen.Add(error);
        }
    }

    sealed class Marker : IDomainEventHandler<Context> { }

    // Both casts would succeed if the two slots were accidentally keyed by the same wire name.
    sealed class Dual : IDomainEventHandler<Context>, IDomainEventHandler<Other.Context>,
        IObserver<IDomainEvent<Context>>, IObserver<IDomainEvent<Other.Context>>
    {
        public readonly List<object> Events = new();
        public void OnNext(IDomainEvent<Context> value) => Events.Add(value);
        public void OnNext(IDomainEvent<Other.Context> value) => Events.Add(value);
        public void OnError(Exception error) => Events.Add(error);
        public void OnCompleted() => Events.Add(this);
    }

    static async Task ContextsAndEmpty()
    {
        var bus = NewBus();
        var a = NewEvent<Context>();
        var b = NewEvent<Other.Context>();
        Check(a.ContextName == b.ContextName && a.MicroserviceVersion == b.MicroserviceVersion, "Wire names must collide");
        bus.Publish(a);
        await bus.PublishAsync(a).WaitAsync(Limit);
        var dual = new Dual();
        bus.Unsubscribe<Context>(dual);
        bus.Subscribe<Context>(new Marker());
        await bus.PublishAsync(a).WaitAsync(Limit);
        bus.Subscribe<Context>(dual);
        bus.Publish(b);
        await bus.PublishAsync(b).WaitAsync(Limit);
        await bus.PublishAsync(a).WaitAsync(Limit);
        Check(dual.Events.Count == 1 && ReferenceEquals(dual.Events[0], a), "Unsubscribed context received event");
        bus.Subscribe<Other.Context>(dual);
        bus.Unsubscribe<Context>(dual);
        bus.Publish(a);
        await bus.PublishAsync(b).WaitAsync(Limit);
        Check(dual.Events.Count == 2 && ReferenceEquals(dual.Events[1], b), "Unsubscribe crossed contexts");
    }

    static async Task OrderAndObservers()
    {
        var log = new Errors();
        var bus = new InMemoryEventBus(log);
        var calls = new List<string>();
        var e = NewEvent<Context>();
        var failure = new InvalidOperationException("projection");
        bus.Subscribe<Context>(new Observer<Context>(_ => { calls.Add("bad"); throw failure; }));
        bus.Subscribe<Context>(new Durable(value => {
            Check(ReferenceEquals(value, e), "Durable received another object");
            calls.Add("save");
            return Task.CompletedTask;
        }));
        bus.Subscribe<Context>(new Both(calls.Add));
        bus.Subscribe<Context>(new Observer<Context>(value => calls.Add(ReferenceEquals(value, e) ? "last" : "wrong")));
        await bus.PublishAsync(e).WaitAsync(Limit);
        Expect(calls, "save", "both.async", "bad", "last");
        calls.Clear();
        bus.Publish(e);
        Expect(calls, "bad", "both.sync", "last");
        Check(log.Seen.Count == 2 && log.Seen.All(ex => ReferenceEquals(ex, failure)), "Expected two logged observer errors");
    }

    static async Task FailureAndCancellation()
    {
        foreach (var mode in new[] { "throw", "fault", "cancel" })
        {
            var bus = NewBus();
            var calls = new List<string>();
            var failure = new InvalidOperationException("write");
            var cancelled = new CancellationToken(canceled: true);
            bus.Subscribe<Context>(new Observer<Context>(_ => calls.Add("observer")));
            bus.Subscribe<Context>(new Durable(_ => { calls.Add("first"); return Task.CompletedTask; }));
            bus.Subscribe<Context>(new Durable(_ => {
                calls.Add(mode);
                return mode switch {
                    "throw" => throw failure,
                    "fault" => Task.FromException(failure),
                    _ => Task.FromCanceled(cancelled)
                };
            }));
            bus.Subscribe<Context>(new Both(calls.Add));
            // PublishAsync takes no cancellation token. A durable handler can return a cancelled task.
            var pending = bus.PublishAsync(NewEvent<Context>());
            try
            {
                await pending.WaitAsync(Limit);
                throw new InvalidDataException("Durable failure was swallowed");
            }
            catch (InvalidOperationException ex) when (mode != "cancel" && ReferenceEquals(ex, failure) && pending.IsFaulted) { }
            catch (OperationCanceledException ex) when (mode == "cancel" && pending.IsCanceled && ex.CancellationToken == cancelled) { }
            Expect(calls, "first", mode);
        }
    }

    static async Task SnapshotAcrossAwait()
    {
        var bus = NewBus();
        var calls = new ConcurrentQueue<string>();
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var first = new Durable(async _ => {
            calls.Enqueue("enter");
            entered.SetResult();
            await release.Task.WaitAsync(Limit);
            calls.Enqueue("exit");
        });
        var second = new Durable(_ => { calls.Enqueue("old.save"); return Task.CompletedTask; });
        var old = new Observer<Context>(_ => calls.Enqueue("old.observe"));
        bus.Subscribe<Context>(old);
        bus.Subscribe<Context>(first);
        bus.Subscribe<Context>(second);
        var e = NewEvent<Context>();
        var pending = Task.Run(() => bus.PublishAsync(e));
        try
        {
            await entered.Task.WaitAsync(Limit);
            Check(!pending.IsCompleted, "Publication completed before durable release");
            Expect(calls, "enter");
            await Task.Run(async () => {
                bus.Unsubscribe<Context>(first);
                bus.Unsubscribe<Context>(second);
                bus.Unsubscribe<Context>(old);
                bus.Subscribe<Context>(new Observer<Context>(_ => calls.Enqueue("new.observe")));
                bus.Subscribe<Context>(new Durable(_ => { calls.Enqueue("new.save"); return Task.CompletedTask; }));
                await bus.PublishAsync(e);
            }).WaitAsync(Limit);
            Expect(calls, "enter", "new.save", "new.observe");
            Check(!pending.IsCompleted, "Another publication released the first one");
        }
        finally { release.TrySetResult(); }
        await pending.WaitAsync(Limit);
        await bus.PublishAsync(e).WaitAsync(Limit);
        Expect(calls, "enter", "new.save", "new.observe", "exit", "old.save", "old.observe", "new.save", "new.observe");
    }

    static async Task DuplicateRemoval()
    {
        var bus = NewBus();
        var calls = new List<string>();
        var repeated = new Both(calls.Add);
        bus.Subscribe<Context>(repeated);
        bus.Subscribe<Context>(new Durable(_ => { calls.Add("middle"); return Task.CompletedTask; }));
        bus.Subscribe<Context>(repeated);
        var e = NewEvent<Context>();
        await bus.PublishAsync(e).WaitAsync(Limit);
        Expect(calls, "both.async", "middle", "both.async");
        calls.Clear();
        bus.Unsubscribe<Context>(repeated);
        await bus.PublishAsync(e).WaitAsync(Limit);
        Expect(calls, "middle", "both.async");
        calls.Clear();
        bus.Unsubscribe<Context>(repeated);
        bus.Unsubscribe<Context>(repeated);
        await bus.PublishAsync(e).WaitAsync(Limit);
        Expect(calls, "middle");
    }

    static async Task ConcurrentChanges()
    {
        var bus = NewBus();
        var calls = new ConcurrentQueue<int>();
        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var changes = Enumerable.Range(0, 32).Select(async i => {
            var handler = new Observer<Context>(_ => calls.Enqueue(i));
            if (i % 2 == 0) bus.Subscribe<Context>(handler);
            await start.Task.WaitAsync(Limit);
            if (i % 2 == 0) bus.Unsubscribe<Context>(handler);
            else bus.Subscribe<Context>(handler);
        }).ToArray();
        start.SetResult();
        await Task.WhenAll(changes).WaitAsync(Limit);
        await bus.PublishAsync(NewEvent<Context>()).WaitAsync(Limit);
        Check(calls.Order().SequenceEqual(Enumerable.Range(0, 32).Where(i => i % 2 != 0)), "Lost concurrent changes");
    }

    public static async Task Run()
    {
        await ContextsAndEmpty();
        await OrderAndObservers();
        await FailureAndCancellation();
        await SnapshotAcrossAwait();
        await DuplicateRemoval();
        await ConcurrentChanges();
        Console.WriteLine("InMemory controls OK: type isolation; durable order; observer errors; cancellation; snapshot; duplicates; concurrent changes");
    }
}
