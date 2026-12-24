using System.Text.RegularExpressions;
using DigiTFactory.Libraries.CommandRepository.Postgres;
using DigiTFactory.Libraries.CommandRepository.Postgres.Configuration;
using DigiTFactory.Libraries.CommandRepository.Postgres.Entities;
using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Microsoft.EntityFrameworkCore;

// Test-only reader/writer. No application configuration, credentials or migrations.
var socket = Environment.GetEnvironmentVariable("DTF_TEST_PG_SOCKET") ?? "";
if (!Regex.IsMatch(socket, @"\A/tmp/dtf-pg\.[A-Za-z0-9]{8}\z") || args is not ["seed" or "verify"])
    throw new ArgumentException("Use postgres/live.sh with the reference checkout");
var connection = $"Host={socket};Port=5432;Database=postgres;Username=dtf_ci;Pooling=false;Timeout=5";
await using var log = new EventStoreDbContext(
    new DbContextOptionsBuilder<EventStoreDbContext>().UseNpgsql(connection).Options,
    new EventStoreOptions());
await using var view = new ReadDb(new DbContextOptionsBuilder<ReadDb>().UseNpgsql(connection).Options);
var serializer = ValueObjectSerializerFactory.CreateDefault(
    new ValueObjectTypeRegistry().Register<StringVo>("str").Register<IntVo>("int"));
var id = Guid.Parse("01234567-89ab-cdef-8123-456789abcdef");
var first = Guid.Parse("89abcdef-0123-4567-8123-000000000001");
var second = Guid.Parse("fedcba98-7654-3210-8000-0123456789ab");
var time = new DateTime(2024, 2, 29, 1, 2, 3, 456, DateTimeKind.Utc);
const string Name = "Привет O'Brien 🦀";
if (args[0] == "seed")
{
    var payload = serializer.Serialize(new Dictionary<string, IValueObject>
    {
        ["name"] = new StringVo(Name), ["count"] = new IntVo(10)
    });
    log.Events.Add(new DomainEventEntry
    {
        Id = id, Version = 42, CorrelationToken = first, CreatedAt = time, BoundedContext = "Scalar",
        CommandName = "Create", SubjectName = "writer .NET", ChangedValueObjectsJson = payload, Result = "Success"
    });
    await log.SaveChangesAsync();
    var writer = new PostgresReadModelStore<TestContext, Projection>(view);
    if (!await writer.UpsertIfNewerAsync(new Projection { Id = id, Version = 42, Snapshot = payload }))
        throw new InvalidDataException("Initial projection was rejected");
    Console.WriteLine("EF seed OK");
    return;
}

var rows = await log.Events.AsNoTracking().Where(e => e.Id == id).OrderBy(e => e.Version).ToListAsync();
if (rows.Count != 2 || rows[0].CreatedAt != time || rows[0].Version != 42 || rows[0].CorrelationToken != first
    || rows[1].Version != 93 || rows[1].CorrelationToken != second || rows[1].CreatedAt.Kind != DateTimeKind.Utc
    || rows[1].BoundedContext != "Scalar" || rows[1].Result != "WithWarnings" || rows[1].CommandName != "Change"
    || rows[1].SubjectName != "writer Rattle") throw new InvalidDataException("Event metadata mismatch");
var delta = serializer.Deserialize(rows[1].ChangedValueObjectsJson);
if (delta.Count != 1 || !Equals(delta["count"], new IntVo(15))) throw new InvalidDataException("Delta mismatch");
var reader = new PostgresReadRepository<TestContext, Projection>(view);
var after = await reader.GetByIdAsync(id) ?? throw new InvalidDataException("Missing projection");
var values = serializer.Deserialize(after.Snapshot);
if (after.Id != id || after.Version != 93 || values.Count != 2 || !Equals(values["count"], new IntVo(15))
    || !Equals(values["name"], new StringVo(Name))) throw new InvalidDataException("Read model mismatch");
Console.WriteLine("EF verify OK");

sealed record StringVo(string Value) : IValueObject;
sealed record IntVo(int Value) : IValueObject;
sealed class TestContext : IBoundedContext { }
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
