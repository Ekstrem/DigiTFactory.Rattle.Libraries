using DigiTFactory.Libraries.ReadRepository.Postgres;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Storage;

// EF owns the table definition. Rattle must consume the physical columns, not a JSON snapshot.
static class ColumnsExchange
{
    sealed record Item(Guid Id, long Version, string Payload, string? Note, int Amount, long Total,
        bool Active, Guid? Linked) : IVersionedReadModel<TestContext>;

    sealed class ColumnDb(DbContextOptions<ColumnDb> options) : DbContext(options)
    {
        protected override void OnModelCreating(ModelBuilder builder)
        {
            var row = builder.Entity<Item>().ToTable("ColumnRows", "ReadModel");
            row.HasKey(x => x.Id);
            row.Property(x => x.Id).ValueGeneratedNever().HasColumnOrder(0);
            row.Property(x => x.Version).HasColumnOrder(1);
            row.Property(x => x.Payload).HasColumnOrder(2).IsRequired();
            row.Property(x => x.Note).HasColumnOrder(3).IsRequired(false);
            row.Property(x => x.Amount).HasColumnOrder(4);
            row.Property(x => x.Total).HasColumnOrder(5);
            row.Property(x => x.Active).HasColumnOrder(6);
            row.Property(x => x.Linked).HasColumnOrder(7);
        }
    }

    static async Task CheckColumns(ColumnDb db)
    {
        var physical = await db.Database.SqlQueryRaw<string>("""
            SELECT column_name || ':' || data_type || ':' || is_nullable AS "Value"
            FROM information_schema.columns
            WHERE table_schema = 'ReadModel' AND table_name = 'ColumnRows'
            ORDER BY ordinal_position
            """).ToArrayAsync();
        if (!physical.SequenceEqual(new[] { "Id:uuid:NO", "Version:bigint:NO", "Payload:text:NO", "Note:text:YES",
                "Amount:integer:NO", "Total:bigint:NO", "Active:boolean:NO", "Linked:uuid:YES" }))
            throw new InvalidDataException("Unexpected ColumnRows schema: " + string.Join(", ", physical));
    }

    public static async Task Run(string connection, bool seed)
    {
        await using var db = new ColumnDb(new DbContextOptionsBuilder<ColumnDb>().UseNpgsql(connection).Options);
        var store = new PostgresReadModelStore<TestContext, Item>(db);
        IReadModelStore<TestContext, Item> writer = store;
        IQueryableReadRepository<TestContext, Item> reader = new PostgresReadRepository<TestContext, Item>(db);
        var id = Guid.Parse("10234567-89ab-4cde-8123-456789abcdef");
        var peer = Guid.Parse("a1b2c3d4-e5f6-4789-abcd-0123456789ab");
        var first = new Item(id, 42, @"EF Тест%_O'Reilly\終", null, int.MinValue, long.MaxValue, true, peer);
        var second = new Item(peer, 42, "ТестXY", "", int.MaxValue, long.MinValue, false, null);
        async Task Expect(Item expected)
        {
            // FindAsync must hit PostgreSQL rather than a previously tracked entity.
            db.ChangeTracker.Clear();
            if (await reader.GetByIdAsync(expected.Id) != expected)
                throw new InvalidDataException($"Wrong column values for {expected.Id} at {expected.Version}");
        }

        if (seed)
        {
            await db.GetService<IRelationalDatabaseCreator>().CreateTablesAsync();
            await writer.UpsertAsync(first);
            await writer.UpsertAsync(second);
        }
        await CheckColumns(db);
        var needle = "Тест%_";
        var matches = reader.GetQueryable().AsNoTracking().Where(x => x.Payload.Contains(needle));
        if (await reader.CountAsync() != (seed ? 2 : 3) || await matches.LongCountAsync() != 1
            || await matches.Select(x => x.Id).SingleAsync() != id)
            throw new InvalidDataException("Expected exactly one literal match in Payload, ignoring Note");
        if (seed)
        {
            await Expect(first);
            await Expect(second);
            Console.WriteLine("EF columns seed OK: 2 rows at 42");
            return;
        }

        var updated = new Item(id, 93, @"Rattle Тест%_O'Reilly\終", "", int.MaxValue, long.MinValue, false, null);
        await Expect(updated);
        await Expect(new Item(peer, 93, "other ТестXY", null, -17, 5_000_000_000L, true, id));
        await Expect(new Item(Guid.Parse("f1e2d3c4-b5a6-4789-bcde-0123456789ab"), 50, "control ТестXY", needle, 0, 0, false, null));
        // The source exposes UpsertIfNewerAsync on the concrete store, not on IReadModelStore.
        foreach (var version in new long[] { 42, 93 })
        {
            if (await store.UpsertIfNewerAsync(first with { Version = version }))
                throw new InvalidDataException("EF overwrote a newer or equal version");
            await Expect(updated);
        }
        var final = first with { Version = 120 };
        if (!await store.UpsertIfNewerAsync(final)) throw new InvalidDataException("EF rejected a newer version");
        await Expect(final);
        Console.WriteLine("EF columns verify OK: 3 rows, 93 -> 120");
    }
}
