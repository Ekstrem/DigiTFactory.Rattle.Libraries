using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using DigiTFactory.Libraries.SeedWorks.Characteristics;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;

static class Keys
{
    sealed class Alpha : IBoundedContext { }
    sealed class Beta : IBoundedContext { }
    sealed record TenantKey(string Id, uint Version) : IComplexKey<string, uint>;
    sealed record Root(int Value) : IAggregateRoot<Alpha>;

    sealed record TenantAggregate(string Id, long Version, Guid CorrelationToken, string CommandName,
        string SubjectName, IDictionary<string, IValueObject> Invariants) : IAggregate<Alpha, string>
    {
        public IDictionary<string, IValueObject> GetValueObjects() => Invariants;
    }

    // The typed AggregateId supplements, rather than replaces, the inherited Guid Id.
    sealed class TenantEvent(string aggregateId, IComplexKey key, ICommandToAggregate command,
        IDictionary<string, IValueObject> changes, IBoundedContextDescription context)
        : DomainEvent<Alpha>(key.Id, key.Version, command, changes, context,
            DomainOperationResultEnum.WithWarnings, "review"), IDomainEvent<Alpha, string>
    {
        public string AggregateId { get; } = aggregateId;
    }

    static Guid Id(byte value) => new(Enumerable.Repeat(value, 16).ToArray());

    public static void Print()
    {
        IComplexKey<string, uint> key = new TenantKey("tenant/17", uint.MaxValue);
        var token = key is IHasCorrelationToken<Guid> ? "token" : "no-token";
        Console.WriteLine($"key|{key.Id}|{key.Version}|{token}");

        var context = BoundedContext<Alpha>.GetInfo();
        IAggregateRoot<Alpha> root = new Root(17);
        IAggregate<Alpha, string> aggregate = new TenantAggregate(key.Id, 42, Id(3), "Previous", "prior",
            new Dictionary<string, IValueObject> { ["n"] = root });
        IAnemicModel<Alpha, string> model = aggregate;
        if (root is IAggregateRoot<Beta> || aggregate is IAggregate<Beta, string> || model is IAnemicModel<Beta, string>)
            throw new InvalidDataException("Aggregate crossed bounded contexts");
        if (model.CorrelationToken != Id(3) || !ReferenceEquals(model.Invariants["n"], root))
            throw new InvalidDataException("Unexpected model token or root");
        var original = (Root)model.GetValueObjects()["n"];
        Console.WriteLine($"aggregate|{context.ContextName}|{model.Id}|{model.Version}|{model.CommandName}|{model.SubjectName}|{original.Value}");

        var command = CommandToAggregate.Commit(Id(2), "Set", "actor", 93);
        IComplexKey envelope = ComplexKey.Create(Id(1), model.Version, command.CorrelationToken);
        IDomainEvent<Alpha, string> ev = new TenantEvent(model.Id, envelope, command,
            new Dictionary<string, IValueObject> { ["n"] = new Root(23) }, context);
        if (ev is IDomainEvent<Beta> || ev.AggregateId != model.Id || ev.CorrelationToken != envelope.CorrelationToken ||
            ev.Command.CorrelationToken != ev.CorrelationToken || ev.MicroserviceVersion != context.MicroserviceVersion ||
            ev.ChangedValueObjects.Count != 1)
            throw new InvalidDataException("Unexpected typed event");
        var changed = (Root)ev.ChangedValueObjects["n"];
        Console.WriteLine($"event|{ev.ContextName}|{ev.AggregateId}|{ev.Id}|{ev.Version}|{ev.CorrelationToken}|" +
            $"{ev.Command.Version}|{ev.Command.CommandName}|{ev.Command.SubjectName}|{ev.Result}|{ev.Reason}|{changed.Value}");

        foreach (var interaction in Enum.GetValues<InteractionOfBoundedContextsEnum>())
            Console.WriteLine($"interaction|{(int)interaction}|{interaction}");
    }
}
