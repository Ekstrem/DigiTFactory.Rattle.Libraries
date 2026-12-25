using DigiTFactory.Libraries.CommandRepository.Postgres.Extensions;
using DigiTFactory.Libraries.CommandRepository.Postgres.Repositories;
using DigiTFactory.Libraries.EventBus.InMemory;
using DigiTFactory.Libraries.EventBus.InMemory.Extensions;
using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.ReadRepository.Postgres.Extensions;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
using Microsoft.Extensions.DependencyInjection;

// Test-only composition using the actual three extensions in the pinned checkout.
static class Composition
{
    public static async Task Check(string connection, IValueObjectSerializer serializer, Guid id, Guid token)
    {
        var services = new ServiceCollection();
        services.AddLogging();
        services.AddEventStorePostgres<TestContext, HistoryModel>(connection);
        services.AddReadStorePostgres<TestContext, Projection, ReadDb>(connection);
        services.AddEventBusInMemory();
        var options = new ServiceProviderOptions { ValidateScopes = true, ValidateOnBuild = true };
        try
        {
            using var invalid = services.BuildServiceProvider(options);
            throw new InvalidDataException("Full ES resolved without its rehydrator");
        }
        catch (AggregateException e) when (e.Flatten().InnerExceptions.Count == 1 &&
            e.Flatten().InnerExceptions[0].Message.Contains("IEventStreamRehydrator", StringComparison.Ordinal)) { }

        services.AddSingleton<IEventStreamRehydrator<TestContext, HistoryModel>>(new ApplyDelta(serializer));
        Replay.Register(services, options, connection, serializer);
        await using var container = services.BuildServiceProvider(options);
        var bus = container.GetRequiredService<InMemoryEventBus>();
        using var a = container.CreateScope();
        using var b = container.CreateScope();
        var first = a.ServiceProvider;
        var second = b.ServiceProvider;
        if (bus != first.GetRequiredService<IEventBus>() || bus != second.GetRequiredService<IEventBusProducer>()
            || bus != second.GetRequiredService<IEventBusConsumer>())
            throw new InvalidDataException("Expected one in-memory bus across both scopes");

        var writer = first.GetRequiredService<IEventStoreRepository<TestContext, HistoryModel>>();
        var reader = first.GetRequiredService<IReadRepository<TestContext, Projection>>();
        var query = first.GetRequiredService<IQueryableReadRepository<TestContext, Projection>>();
        var view = first.GetRequiredService<IReadModelStore<TestContext, Projection>>();
        if (writer is not FullEventSourcingRepository<TestContext, HistoryModel>
            || !ReferenceEquals(writer, first.GetRequiredService<IAnemicModelRepository<TestContext, HistoryModel>>())
            || ReferenceEquals(writer, second.GetRequiredService<IEventStoreRepository<TestContext, HistoryModel>>())
            || reader is not PostgresReadRepository<TestContext, Projection>
            || query is not PostgresReadRepository<TestContext, Projection> || ReferenceEquals(reader, query)
            || view is not PostgresReadModelStore<TestContext, Projection>
            || !ReferenceEquals(reader, first.GetRequiredService<IReadRepository<TestContext, Projection>>())
            || ReferenceEquals(reader, second.GetRequiredService<IReadRepository<TestContext, Projection>>())
            || ReferenceEquals(view, second.GetRequiredService<IReadModelStore<TestContext, Projection>>()))
            throw new InvalidDataException("Expected scoped event and read stores");

        // Read real rows produced by both platforms through the container, not just constructors.
        var history = await writer.GetById(id, default);
        var row = await reader.GetByIdAsync(id);
        if (!history.Select(x => x.Version).SequenceEqual(new long[] { 42, 93 }) || history[0].CorrelationToken != token
            || row?.Version != 93 || !Equals(serializer.Deserialize(row.Snapshot)["count"], new IntVo(15)))
            throw new InvalidDataException("The configured stores did not see the exchanged data");
        await Replay.Check(first, second, serializer, row);

        var consumer = first.GetRequiredService<IEventBusConsumer>();
        var producer = second.GetRequiredService<IEventBusProducer>();
        var observer = new Observer();
        var notification = new DomainEvent<TestContext>(id, 1, CommandToAggregate.Commit(token, "probe", "test"),
            new Dictionary<string, IValueObject>(), BoundedContext<TestContext>.GetInfo(),
            DomainOperationResultEnum.Success, string.Empty);
        consumer.Subscribe<TestContext>(observer);
        await producer.PublishAsync(notification);
        if (observer.Calls != 1 || !ReferenceEquals(observer.Last, notification))
            throw new InvalidDataException("Subscription was not shared");
        consumer.Unsubscribe<TestContext>(observer);
        await producer.PublishAsync(notification);
        if (observer.Calls != 1) throw new InvalidDataException("Unexpected duplicate delivery");
    }

    sealed class Observer : IDomainEventHandler<TestContext>, IObserver<IDomainEvent<TestContext>>
    {
        public int Calls { get; private set; }
        public IDomainEvent<TestContext>? Last { get; private set; }
        public void OnNext(IDomainEvent<TestContext> value) { Calls++; Last = value; }
        public void OnError(Exception error) { }
        public void OnCompleted() { }
    }
}
