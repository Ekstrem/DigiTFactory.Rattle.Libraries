using System.Text.Json;
using System.Text.RegularExpressions;
using DigiTFactory.Libraries.CommandRepository.Postgres;
using DigiTFactory.Libraries.CommandRepository.Postgres.Configuration;
using DigiTFactory.Libraries.CommandRepository.Postgres.Entities;
using DigiTFactory.Libraries.CommandRepository.Postgres.Repositories;
using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging.Abstractions;

// Match the in-process bus separately, without creating any database objects.
if (args is ["bus"])
{
    await BusControls.Run();
    return;
}

// Test-only reader/writer. No application configuration, credentials or migrations.
var socket = Environment.GetEnvironmentVariable("DTF_TEST_PG_SOCKET") ?? "";
if (!Regex.IsMatch(socket, @"\A/tmp/dtf-pg\.[A-Za-z0-9]{8}\z")
    || args is not ["seed" or "verify" or "composition" or "fold-seed" or "fold-verify" or "columns-seed" or "columns-verify"])
    throw new ArgumentException("Use postgres/live.sh with the reference checkout");
var custom = args[0] is "fold-seed" or "fold-verify";
var connection = $"Host={socket};Port=5432;Database=postgres;Username=dtf_ci;Pooling=false;Timeout=5";
if (args[0] is "columns-seed" or "columns-verify")
{
    await ColumnsExchange.Run(connection, args[0] == "columns-seed");
    return;
}
await using var log = new EventStoreDbContext(
    new DbContextOptionsBuilder<EventStoreDbContext>().UseNpgsql(connection).Options,
    new EventStoreOptions { SchemaName = custom ? "FoldCommands" : "Commands" });
await using var view = new ReadDb(new DbContextOptionsBuilder<ReadDb>().UseNpgsql(connection).Options);
var serializer = ValueObjectSerializerFactory.CreateDefault(
    new ValueObjectTypeRegistry().Register<StringVo>("str").Register<IntVo>("int"));
var id = Guid.Parse("01234567-89ab-cdef-8123-456789abcdef");
var first = Guid.Parse("89abcdef-0123-4567-8123-000000000001");
var second = Guid.Parse("fedcba98-7654-3210-8000-0123456789ab");
var stateId = Guid.Parse("11223344-5566-4788-99aa-bbccddeeff00");
var stateFirst = Guid.Parse("89abcdef-0123-4567-8123-000000000002");
var stateSecond = Guid.Parse("fedcba98-7654-3210-8000-0123456789ac");
var time = new DateTime(2024, 2, 29, 1, 2, 3, 456, DateTimeKind.Utc);
const string Name = "Привет O'Brien 🦀";
if (custom)
{
    await FoldExchange.Run(log, serializer, args[0] == "fold-seed");
    return;
}
if (args[0] == "composition")
{
    await Composition.Check(connection, serializer, id, first);
    Console.WriteLine("EF composition OK: cancelled at 42, resumed to 93; both rebuilds match incremental");
    return;
}
if (args[0] == "seed")
{
    var payload = serializer.Serialize(new Dictionary<string, IValueObject>
    {
        ["name"] = new StringVo(Name), ["count"] = new IntVo(10)
    });
    // AggregateJson is this exchange's contract, not a built-in .NET aggregate format.
    // Only the nested values array is the original SeedWorks JsonEnvelope.
    using var envelope = JsonDocument.Parse(payload);
    string SeedAggregate(Guid aggregateId, Guid token) => JsonSerializer.Serialize(new
    {
        schemaVersion = 1, id = aggregateId, version = 42, correlationToken = token,
        context = "Scalar", contextVersion = 1, command = "Create", subject = "writer .NET",
        values = envelope.RootElement
    });
    log.Events.Add(new DomainEventEntry
    {
        Id = id, Version = 42, CorrelationToken = first, CreatedAt = time, BoundedContext = "Scalar",
        CommandName = "Create", SubjectName = "writer .NET", ChangedValueObjectsJson = payload, Result = "Success"
    });
    log.Snapshots.Add(new SnapshotEntry
    {
        Id = id, Version = 42, CreatedAt = time, AggregateJson = SeedAggregate(id, first)
    });
    log.AggregateStates.Add(new AggregateStateEntry
    {
        Id = stateId, Version = 42, UpdatedAt = time, AggregateJson = SeedAggregate(stateId, stateFirst)
    });
    await log.SaveChangesAsync();
    var writer = new PostgresReadModelStore<TestContext, Projection>(view);
    if (!await writer.UpsertIfNewerAsync(new Projection { Id = id, Version = 42, Snapshot = payload }))
        throw new InvalidDataException("Initial projection was rejected");
    await Queries.Seed(connection);
    Console.WriteLine("EF seed OK: 7 query rows");
    return;
}

var rows = await log.Events.AsNoTracking().Where(e => e.Id == id).OrderBy(e => e.Version).ToListAsync();
if (rows.Count != 2 || rows[0].CreatedAt != time || rows[0].Version != 42 || rows[0].CorrelationToken != first
    || rows[0].CreatedAt.Kind != DateTimeKind.Utc
    || rows[1].Version != 93 || rows[1].CorrelationToken != second || rows[1].CreatedAt.Kind != DateTimeKind.Utc
    || rows[1].BoundedContext != "Scalar" || rows[1].Result != "WithWarnings" || rows[1].CommandName != "Change"
    || rows[1].SubjectName != "writer Rattle") throw new InvalidDataException("Event metadata mismatch");
var delta = serializer.Deserialize(rows[1].ChangedValueObjectsJson);
if (delta.Count != 1 || !Equals(delta["count"], new IntVo(15))) throw new InvalidDataException("Delta mismatch");

var snapshots = await log.Snapshots.AsNoTracking().OrderBy(s => s.Version).ToListAsync();
if (snapshots.Count != 2 || snapshots[0].Id != id || snapshots[0].Version != 42
    || snapshots[0].CreatedAt != time || snapshots[0].CreatedAt.Kind != DateTimeKind.Utc
    || snapshots[1].Id != id || snapshots[1].Version != 93
    || snapshots[1].CreatedAt <= time || snapshots[1].CreatedAt.Kind != DateTimeKind.Utc)
    throw new InvalidDataException("Snapshot rows mismatch");
VerifyAggregate(snapshots[0].AggregateJson, id, 42, first, "Create", "writer .NET", 10);
VerifyAggregate(snapshots[1].AggregateJson, id, 93, second, "Change", "writer Rattle", 15);

var state = await log.AggregateStates.AsNoTracking().SingleAsync();
if (state.Id != stateId || state.Version != 93 || state.UpdatedAt <= time || state.UpdatedAt.Kind != DateTimeKind.Utc)
    throw new InvalidDataException("Current state mismatch");
if (await log.Events.AnyAsync(e => e.Id == stateId)) throw new InvalidDataException("State-only event persisted");
VerifyAggregate(state.AggregateJson, stateId, 93, stateSecond, "Change", "writer Rattle", 25);

var reader = new PostgresReadRepository<TestContext, Projection>(view);
var after = await reader.GetByIdAsync(id) ?? throw new InvalidDataException("Missing projection");
var values = serializer.Deserialize(after.Snapshot);
if (after.Id != id || after.Version != 93 || values.Count != 2 || !Equals(values["count"], new IntVo(15))
    || !Equals(values["name"], new StringVo(Name))) throw new InvalidDataException("Read model mismatch");

// Invoke the source Full ES implementation, not just EF row queries. The first
// token addresses a historical prefix even after the Rattle update has committed.
var source = new FullEventSourcingRepository<TestContext, HistoryModel>(log,
    NullLogger<FullEventSourcingRepository<TestContext, HistoryModel>>.Instance, new ApplyDelta(serializer));
var initial = await source.GetByCorrelationToken(first, default);
var latest = await source.GetByCorrelationToken(second, default);
if (initial.Id != id || initial.Version != 42 || initial.CorrelationToken != first
    || initial.CommandName != "Create" || initial.SubjectName != "writer .NET"
    || !Equals(initial.GetValueObjects()["count"], new IntVo(10))
    || latest.Id != id || latest.Version != 93 || latest.CorrelationToken != second
    || latest.CommandName != "Change" || latest.SubjectName != "writer Rattle"
    || !Equals(latest.GetValueObjects()["count"], new IntVo(15))
    || !Equals(latest.GetValueObjects()["name"], new StringVo(Name))
    || await source.GetByCorrelationToken(stateSecond, default) is not null)
    throw new InvalidDataException("Full ES correlation mismatch");

// Prove the lack of uniqueness without choosing which of two unordered hits wins.
await using (var probe = await log.Database.BeginTransactionAsync())
{
    await source.SaveEventAsync(new DomainEventEntry
    {
        Id = Guid.Parse("22334455-6677-4899-aabb-ccddeeff0011"), Version = 100, CorrelationToken = first,
        CreatedAt = time, BoundedContext = "Scalar", CommandName = "Create", SubjectName = "duplicate",
        ChangedValueObjectsJson = rows[0].ChangedValueObjectsJson, Result = "Success"
    });
    if (await log.Events.CountAsync(e => e.CorrelationToken == first) != 2)
        throw new InvalidDataException("Expected a nonunique token");
    await probe.RollbackAsync();
}
if (await log.Events.CountAsync(e => e.CorrelationToken == first) != 1)
    throw new InvalidDataException("Duplicate token probe not rolled back");
await Queries.Check(connection);
Console.WriteLine("EF verify OK: Full ES correlation 42/93/miss, duplicate accepted and rolled back; IQueryable OK");

void VerifyAggregate(string json, Guid aggregateId, long version, Guid token, string command, string subject, int count)
{
    using var document = JsonDocument.Parse(json);
    var model = document.RootElement;
    if (model.EnumerateObject().Count() != 9 || model.GetProperty("schemaVersion").GetInt32() != 1
        || model.GetProperty("id").GetString() != aggregateId.ToString("D")
        || model.GetProperty("version").GetInt64() != version
        || model.GetProperty("correlationToken").GetString() != token.ToString("D")
        || model.GetProperty("context").GetString() != "Scalar" || model.GetProperty("contextVersion").GetInt32() != 1
        || model.GetProperty("command").GetString() != command || model.GetProperty("subject").GetString() != subject)
        throw new InvalidDataException($"Aggregate metadata mismatch: {aggregateId} v{version}");
    var envelope = model.GetProperty("values");
    var full = serializer.Deserialize(envelope.GetRawText());
    if (envelope.GetArrayLength() != 2 || full.Count != 2 || !Equals(full["name"], new StringVo(Name))
        || !Equals(full["count"], new IntVo(count)))
        throw new InvalidDataException($"Aggregate values mismatch: {aggregateId} v{version}");
}

sealed record StringVo(string Value) : IValueObject;
sealed record IntVo(int Value) : IValueObject;
sealed class TestContext : IBoundedContext { }
sealed record HistoryModel(Guid Id, long Version, Guid CorrelationToken, string CommandName, string SubjectName,
    IDictionary<string, IValueObject> Invariants) : IAnemicModel<TestContext>
{
    public IDictionary<string, IValueObject> GetValueObjects() => Invariants;
}
sealed class ApplyDelta(IValueObjectSerializer serializer) : IEventStreamRehydrator<TestContext, HistoryModel>
{
    public IReadOnlyList<HistoryModel> Rehydrate(IReadOnlyList<DomainEventEntry> events)
    {
        var result = new List<HistoryModel>();
        var data = new Dictionary<string, IValueObject>();
        foreach (var e in events)
        {
            foreach (var pair in serializer.Deserialize(e.ChangedValueObjectsJson)) data[pair.Key] = pair.Value;
            result.Add(new HistoryModel(e.Id, e.Version, e.CorrelationToken, e.CommandName, e.SubjectName,
                new Dictionary<string, IValueObject>(data)));
        }
        return result;
    }
}
sealed class Projection : IVersionedReadModel<TestContext>
{
    public Guid Id { get; set; }
    public long Version { get; set; }
    public string Snapshot { get; set; } = "";
}
sealed class ReadDb(DbContextOptions<ReadDb> options) : DbContext(options)
{
    protected override void OnModelCreating(ModelBuilder builder) =>
        builder.Entity<Projection>().ToTable("Current", "ReadModel").HasKey(x => x.Id);
}
