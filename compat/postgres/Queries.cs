using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.ReadRepository.Postgres.Extensions;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;

// Test-only, shared with the Rattle reader on the private postgres/live.sh cluster.
static class Queries
{
    sealed class QueryDb(DbContextOptions<QueryDb> options) : DbContext(options)
    {
        protected override void OnModelCreating(ModelBuilder builder) =>
            builder.Entity<Projection>().ToTable("QueryRows", "ReadModel").HasKey(x => x.Id);
    }

    static Guid Id(byte key) => new(Enumerable.Repeat(key, 16).ToArray());

    public static async Task Seed(string connection)
    {
        await using var db = new QueryDb(new DbContextOptionsBuilder<QueryDb>().UseNpgsql(connection).Options);
        await using var transaction = await db.Database.BeginTransactionAsync();
        await db.Database.ExecuteSqlRawAsync("""
            CREATE TABLE "ReadModel"."QueryRows" (
                "Id" uuid PRIMARY KEY, "Version" bigint NOT NULL, "Snapshot" text NOT NULL
            )
            """);
        // Flush each insert separately so EF cannot reorder the batch by primary key.
        foreach (var (key, version, snapshot) in new (byte, long, string)[]
        {
            (6, 93, "xТест%_B"), (1, 42, "noise"), (7, 150, @"O'Reilly\конец"),
            (4, 93, "Тест%_C"), (3, 50, "Тест%_B"), (5, 120, "ТестXXA"), (2, 93, "Тест%_A")
        })
        {
            db.Add(new Projection { Id = Id(key), Version = version, Snapshot = snapshot });
            if (await db.SaveChangesAsync() != 1) throw new InvalidDataException("Expected one query fixture insert");
        }
        await transaction.CommitAsync();
    }

    static IOrderedQueryable<Projection> Ordered(IQueryable<Projection> rows) =>
        rows.OrderByDescending(x => x.Version).ThenBy(x => x.Id);

    static async Task Expect(string name, IQueryable<Projection> query, params byte[] keys)
    {
        var ids = await query.Select(x => x.Id).ToArrayAsync();
        if (!ids.SequenceEqual(keys.Select(Id))) throw new InvalidDataException($"Query mismatch: {name}");
    }

    public static async Task Check(string connection)
    {
        var services = new ServiceCollection();
        services.AddReadStorePostgres<TestContext, Projection, QueryDb>(connection);
        await using var container = services.BuildServiceProvider(new ServiceProviderOptions
            { ValidateScopes = true, ValidateOnBuild = true });
        await using var scope = container.CreateAsyncScope();
        var repository = scope.ServiceProvider.GetRequiredService<IQueryableReadRepository<TestContext, Projection>>();
        if (repository is not PostgresReadRepository<TestContext, Projection>)
            throw new InvalidDataException("Expected the source PostgreSQL query provider");

        var rows = repository.GetQueryable().AsNoTracking();
        var window = rows.Where(x => x.Version >= 50 && x.Version <= 93);
        var needle = "Тест%_";
        var matches = window.Where(x => x.Snapshot.Contains(needle));
        if (await rows.LongCountAsync() != 7 || await matches.LongCountAsync() != 4)
            throw new InvalidDataException("Unexpected unpaged query count");
        await Expect("version bounds", Ordered(window), 2, 4, 6, 3);
        await Expect("contains", Ordered(matches), 2, 4, 6, 3);
        await Expect("prefix", Ordered(window.Where(x => x.Snapshot.StartsWith(needle))), 2, 4, 3);
        const int page = 2, size = 2;
        await Expect("offset page", Ordered(matches).Skip((page - 1) * size).Take(size), 6, 3);
        var cursorId = Id(4);
        const long cursorVersion = 93;
        var tail = matches.Where(x => x.Version < cursorVersion ||
            (x.Version == cursorVersion && x.Id.CompareTo(cursorId) > 0));
        await Expect("keyset page", Ordered(tail).Take(size), 6, 3);

        // Row 5 would match an unescaped LIKE pattern, but is outside the version window.
        await Expect("literal contains", Ordered(rows.Where(x => x.Snapshot.Contains(needle))), 2, 4, 6, 3);
        await Expect("literal prefix", Ordered(rows.Where(x => x.Snapshot.StartsWith(needle))), 2, 4, 3);
        // Check each wildcard independently: escaping only one can also exclude row 5.
        await Expect("literal percent", Ordered(rows.Where(x => x.Snapshot.Contains("%"))), 2, 4, 6, 3);
        await Expect("literal underscore", Ordered(rows.Where(x => x.Snapshot.Contains("_"))), 2, 4, 6, 3);
        await Expect("percent in prefix", Ordered(rows.Where(x => x.Snapshot.StartsWith("Тест%"))), 2, 4, 3);
        await Expect("underscore in prefix", rows.Where(x => x.Snapshot.StartsWith("Тест_")));
        var prefix = @"O'Reilly\";
        var fragment = @"'Reilly\кон";
        await Expect("escaped prefix", rows.Where(x => x.Snapshot.StartsWith(prefix)), 7);
        await Expect("escaped contains", rows.Where(x => x.Snapshot.Contains(fragment)), 7);
        await Expect("escaped exact", rows.Where(x => x.Snapshot == @"O'Reilly\конец"), 7);
        var one = await rows.SingleAsync(x => x.Id == cursorId && x.Version == cursorVersion);
        if (one.Snapshot != "Тест%_C") throw new InvalidDataException("Unexpected query snapshot");
        var empty = rows.Where(x => x.Id == cursorId && x.Version == 50);
        if (await empty.LongCountAsync() != 0) throw new InvalidDataException("Expected zero matching rows");
        await Expect("wrong version for ID", empty);

        using var stop = new CancellationTokenSource();
        stop.Cancel();
        try
        {
            await Ordered(matches).Take(size).ToArrayAsync(stop.Token);
            throw new InvalidDataException("Query ignored cancellation");
        }
        catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
    }
}
