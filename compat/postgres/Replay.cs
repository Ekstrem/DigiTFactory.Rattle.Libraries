using DigiTFactory.Libraries.CommandRepository.Postgres.Entities;
using DigiTFactory.Libraries.CommandRepository.Postgres.Extensions;
using DigiTFactory.Libraries.CommandRepository.Postgres.Repositories;
using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;

// Test adapter only: the rebuild service and EF stores are the original libraries.
static class Replay
{
    public static void Register(IServiceCollection services, ServiceProviderOptions options, string connection,
        IValueObjectSerializer serializer)
    {
        services.AddEventStoreRebuild<TestContext>();
        try
        {
            using var invalid = services.BuildServiceProvider(options);
            throw new InvalidDataException("Rebuild resolved without its projector");
        }
        catch (AggregateException e) when (e.Flatten().InnerExceptions.Count == 1 &&
            e.Flatten().InnerExceptions[0].Message.Contains("IEventProjector", StringComparison.Ordinal)) { }
        services.AddDbContext<RebuiltDb>(o => o.UseNpgsql(connection));
        services.AddScoped<IEventProjector>(p => new Projector(p.GetRequiredService<IServiceScopeFactory>(), serializer));
    }

    public static async Task Check(IServiceProvider first, IServiceProvider second, IValueObjectSerializer serializer,
        Projection incremental)
    {
        var db = first.GetRequiredService<RebuiltDb>();
        await db.Database.ExecuteSqlRawAsync("""
            CREATE TABLE "ReadModel"."RebuiltDotnet" (LIKE "ReadModel"."Current" INCLUDING ALL)
            """);
        var service = first.GetRequiredService<IRebuildService<TestContext>>();
        var retry = second.GetRequiredService<IRebuildService<TestContext>>();
        var interrupted = (Projector)first.GetRequiredService<IEventProjector>();
        var completed = (Projector)second.GetRequiredService<IEventProjector>();
        if (service is not EventStoreRebuildService<TestContext> || ReferenceEquals(service, retry)
            || ReferenceEquals(interrupted, completed)) throw new InvalidDataException("Expected scoped rebuild");

        using var stop = new CancellationTokenSource();
        interrupted.StopAfterWrite = stop;
        try
        {
            await service.RebuildAsync(stop.Token);
            throw new InvalidDataException("Rebuild ignored cancellation after first write");
        }
        catch (OperationCanceledException e) when (e.CancellationToken == stop.Token && stop.IsCancellationRequested) { }
        var prefix = await db.Set<Projection>().AsNoTracking().SingleAsync();
        if (prefix.Id != incremental.Id || prefix.Version != 42 || !Equals(serializer.Deserialize(prefix.Snapshot)["count"], new IntVo(10))
            || !interrupted.Trace.SequenceEqual(new[] { (42L, true, stop.Token) }))
            throw new InvalidDataException("Cancelled rebuild did not preserve the first row");

        using var live = new CancellationTokenSource();
        var token = live.Token;
        await retry.RebuildAsync(token);
        await retry.RebuildAsync(token);
        if (!completed.Trace.SequenceEqual(new[] { (42L, false, token), (93L, true, token), (42L, false, token), (93L, false, token) }))
            throw new InvalidDataException("Unexpected replay order, write count or cancellation token");
        var original = await db.Set<Projection>().AsNoTracking().SingleAsync();
        var peer = await db.Set<Projection>().FromSqlRaw("""SELECT * FROM "ReadModel"."RebuiltRattle" """)
            .AsNoTracking().SingleAsync();
        var expected = serializer.Deserialize(incremental.Snapshot);
        foreach (var row in new[] { original, peer })
        {
            var actual = serializer.Deserialize(row.Snapshot);
            if (row.Id != incremental.Id || row.Version != 93 || actual.Count != expected.Count
                || !expected.All(p => Equals(actual[p.Key], p.Value)))
                throw new InvalidDataException("Rebuild disagrees with incremental projection");
        }
    }

    sealed class RebuiltDb(DbContextOptions<RebuiltDb> options) : DbContext(options)
    {
        protected override void OnModelCreating(ModelBuilder builder) =>
            builder.Entity<Projection>().ToTable("RebuiltDotnet", "ReadModel").HasKey(x => x.Id);
    }

    sealed class Projector(IServiceScopeFactory factory, IValueObjectSerializer serializer) : IEventProjector
    {
        public CancellationTokenSource? StopAfterWrite { get; set; }
        public List<(long, bool, CancellationToken)> Trace { get; } = new();

        public async Task ProjectAsync(DomainEventEntry entry, CancellationToken ct = default)
        {
            using var scope = factory.CreateScope();
            var db = scope.ServiceProvider.GetRequiredService<RebuiltDb>();
            var reader = new PostgresReadRepository<TestContext, Projection>(db);
            var writer = new PostgresReadModelStore<TestContext, Projection>(db);
            var old = await reader.GetByIdAsync(entry.Id, ct);
            var values = serializer.Deserialize(old?.Snapshot ?? "[]").ToDictionary(p => p.Key, p => p.Value);
            foreach (var pair in serializer.Deserialize(entry.ChangedValueObjectsJson)) values[pair.Key] = pair.Value;
            var next = new Projection { Id = entry.Id, Version = entry.Version, Snapshot = serializer.Serialize(values) };
            var written = await writer.UpsertIfNewerAsync(next, ct);
            Trace.Add((entry.Version, written, ct));
            if (written) StopAfterWrite?.Cancel();
        }
    }
}
