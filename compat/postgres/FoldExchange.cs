using DigiTFactory.Libraries.CommandRepository.Postgres;
using DigiTFactory.Libraries.CommandRepository.Postgres.Entities;
using DigiTFactory.Libraries.CommandRepository.Postgres.Repositories;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Storage;
using Microsoft.Extensions.Logging.Abstractions;

// Every invocation is a fresh process: the EF model cache for Commands is not reused.
sealed class FoldExchange(IValueObjectSerializer serializer) : IEventStreamRehydrator<TestContext, HistoryModel>
{
    private static readonly Guid Id = Guid.Parse("11445566-7788-499a-bbcc-0123456789ab");
    private static readonly (long Version, int Count, int Added, Guid Token)[] Expected =
    [
        (42, 10, 10, Guid.Parse("11000000-1111-4111-8111-000000000001")),
        (50, 15, 15, Guid.Parse("11000000-1111-4111-8111-000000000002")),
        (93, 23, 15, Guid.Parse("11000000-1111-4111-8111-000000000003"))
    ];

    public IReadOnlyList<HistoryModel> Rehydrate(IReadOnlyList<DomainEventEntry> events)
    {
        var result = new List<HistoryModel>();
        int count = 0, added = 0;
        foreach (var e in events)
        {
            var delta = serializer.Deserialize(e.ChangedValueObjectsJson);
            if (e.BoundedContext != "Scalar" || delta.Count != 1) throw new InvalidDataException("Invalid fold entry");
            if (e.CommandName == "Add" && delta["inc"] is IntVo inc)
            {
                count = checked(count + inc.Value);
                added = checked(added + inc.Value);
            }
            else if (e.CommandName == "Set" && delta["count"] is IntVo current) count = current.Value;
            else throw new InvalidDataException("Wrong fold command or value");
            result.Add(new HistoryModel(e.Id, e.Version, e.CorrelationToken, e.CommandName, e.SubjectName,
                new Dictionary<string, IValueObject> { ["count"] = new IntVo(count), ["added"] = new IntVo(added) }));
        }
        return result;
    }

    private static void Check(HistoryModel model, int index)
    {
        var expected = Expected[index];
        if (model.Id != Id || model.Version != expected.Version || model.CorrelationToken != expected.Token
            || model.SubjectName != (index < 2 ? "writer .NET" : "writer Rattle")
            || model.CommandName != (index < 2 ? "Add" : "Set") || model.Invariants.Count != 2
            || !Equals(model.Invariants["count"], new IntVo(expected.Count))
            || !Equals(model.Invariants["added"], new IntVo(expected.Added)))
            throw new InvalidDataException($"Incorrect fold at {expected.Version}");
    }

    public static async Task Run(EventStoreDbContext db, IValueObjectSerializer serializer, bool seed)
    {
        var repo = new FullEventSourcingRepository<TestContext, HistoryModel>(db,
            NullLogger<FullEventSourcingRepository<TestContext, HistoryModel>>.Instance, new FoldExchange(serializer));
        if (seed)
        {
            // EnsureCreated would skip a new schema in an already populated database.
            await db.GetService<IRelationalDatabaseCreator>().CreateTablesAsync();
            for (int i = 0; i < 2; i++)
            {
                await repo.SaveEventAsync(new DomainEventEntry
                {
                    Id = Id, Version = Expected[i].Version, CorrelationToken = Expected[i].Token,
                    CommandName = "Add", SubjectName = "writer .NET", BoundedContext = "Scalar", Result = "Success",
                    CreatedAt = DateTime.UnixEpoch.AddMilliseconds(Expected[i].Version),
                    ChangedValueObjectsJson = serializer.Serialize(new Dictionary<string, IValueObject>
                        { ["inc"] = new IntVo(i == 0 ? 10 : 5) })
                });
            }
            db.ChangeTracker.Clear();
        }
        var history = await repo.GetById(Id, default);
        int length = seed ? 2 : 3;
        if (history.Count != length || await repo.GetEventCountAsync(Id) != length)
            throw new InvalidDataException("Unexpected number of custom Full ES events");
        for (int i = 0; i < length; i++)
        {
            Check(history[i], i);
            Check(await repo.GetByCorrelationToken(Expected[i].Token, default), i);
        }
        Check(await repo.GetByIdAndVersion(Id, 49, default), 0);
        Check(await repo.GetByIdAndVersion(Id, 92, default), 1);
        if (await repo.GetByCorrelationToken(Guid.Empty, default) is not null)
            throw new InvalidDataException("Unexpected fold token");
        if (!seed)
        {
            var last = await db.Events.AsNoTracking().SingleAsync(e => e.Id == Id && e.Version == 93);
            var delta = serializer.Deserialize(last.ChangedValueObjectsJson);
            if (last.Result != "WithWarnings" || last.CreatedAt.Kind != DateTimeKind.Utc || delta.Count != 1
                || !Equals(delta["count"], new IntVo(23))) throw new InvalidDataException("Wrong stored Set delta");
        }
        Console.WriteLine(seed ? "EF fold seed OK: Add 10 + 5" : "EF fold verify OK: Set 23, added 15");
    }
}
