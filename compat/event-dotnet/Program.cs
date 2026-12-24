using System.Text.Json;
using System.Text.Json.Nodes;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Kafka = DigiTFactory.Libraries.EventBus.Kafka.DomainEventSerializer;
using Postgres = DigiTFactory.Libraries.EventBus.Postgres.DomainEventSerializer;

static class Program
{
    const string AggregateId = "10000000-0000-0000-0000-000000000001";
    const string CorrelationToken = "20000000-0000-0000-0000-000000000002";
    const string CreatedAt = "2025-03-04T05:06:07.1234567Z";
    static readonly JsonSerializerOptions CamelCase = new() { PropertyNamingPolicy = JsonNamingPolicy.CamelCase };

    public static int Main(string[] args)
    {
        if (args.Length > 1)
        {
            Console.Error.WriteLine("Usage: Reference [transport.json]");
            return 2;
        }

        var name = "full";
        try
        {
            using var input = args.Length == 1 ? JsonDocument.Parse(File.ReadAllText(args[0])) : null;
            var vectors = new JsonElement[2];
            if (input != null) Require(input.RootElement.GetArrayLength() == vectors.Length);
            for (var i = 0; i < vectors.Length; i++)
            {
                var full = i == 0;
                name = full ? "full" : "empty";
                var wire = input == null ? Produce(full) : input.RootElement[i];
                var decoded = Kafka.Deserialize(wire.GetRawText());
                // DTO defaults could hide missing fields; check both the wire and the decoded values.
                CheckEnvelope(wire, full);
                CheckEnvelope(JsonSerializer.SerializeToElement(decoded, CamelCase), full);
                vectors[i] = wire;
            }
            if (input == null) Console.WriteLine(JsonSerializer.Serialize(vectors));
            else Console.WriteLine("2 transport vectors accepted by Kafka");
            return 0;
        }
        catch (Exception error)
        {
            // Parser messages can contain input values. Report only the vector and error class.
            Console.Error.WriteLine($"Mismatch in transport/{name} ({error.GetType().Name})");
            return 1;
        }
    }

    // Examples/EventBus.Serialization.Tests/EventBusSerializationTests.cs
    static JsonElement Produce(bool full)
    {
        var command = CommandToAggregate.Commit(Guid.Parse(CorrelationToken), "TestCommand", "test-subject", 50L);
        var values = new Dictionary<string, IValueObject>();
        if (full)
        {
            values["StringVo"] = new StringVo("hello", "Привет, мир!", "😀🚀🔥");
            values["Int64Vo"] = new Int64Vo(42, long.MaxValue, null);
            values["BoolVo"] = new BoolVo(true, false);
            values["GuidVo"] = new GuidVo(Guid.Parse("a1a1a1a1-b2b2-c3c3-d4d4-e5e5e5e5e5e5"), null);
            values["CollectionVo"] = new CollectionVo(["one", "two", "three"], new NestedChild("inner", 7));
            values["DictionaryVo"] = new DictionaryVo(new() { ["key1"] = "value1", ["ключ2"] = "значение2" });
        }
        var domainEvent = new DomainEvent<SerializationTestContext>(Guid.Parse(AggregateId), 42L,
            command, values, new TestContextDescription(),
            full ? DomainOperationResultEnum.WithWarnings : DomainOperationResultEnum.Success,
            full ? "test reason" : string.Empty);

        var kafka = JsonNode.Parse(Kafka.Serialize(domainEvent))!.AsObject();
        var postgres = JsonSerializer.SerializeToNode(Postgres.ToEnvelope(domainEvent), CamelCase)!.AsObject();
        CheckEnvelope(Normalize(postgres), full);
        return Normalize(kafka);
    }

    // Each adapter samples UtcNow independently. Normalize only that field after serialization.
    static JsonElement Normalize(JsonObject wire)
    {
        var timestamp = wire["createdAt"]!.GetValue<DateTime>();
        Require(timestamp.Kind == DateTimeKind.Utc && timestamp != default);
        wire["createdAt"] = CreatedAt;
        return JsonSerializer.SerializeToElement(wire);
    }

    static void CheckEnvelope(JsonElement wire, bool full)
    {
        // Exactly eleven properties, all required by their case-sensitive names below.
        Require(wire.EnumerateObject().Count() == 11
            && wire.GetProperty("aggregateId").GetString() == AggregateId
            && wire.GetProperty("version").GetInt64() == 42
            && wire.GetProperty("correlationToken").GetString() == CorrelationToken
            && wire.GetProperty("boundedContext").GetString() == "TestBc"
            && wire.GetProperty("commandName").GetString() == "TestCommand"
            && wire.GetProperty("subjectName").GetString() == "test-subject"
            && wire.GetProperty("commandVersion").GetInt64() == 50
            && wire.GetProperty("result").GetString() == (full ? "WithWarnings" : "Success")
            && wire.GetProperty("reason").GetString() == (full ? "test reason" : "")
            && wire.GetProperty("createdAt").GetString() == CreatedAt);

        // Independent of either adapter's serializer and its runtime-type handling.
        const string fullPayload = """
            {
              "StringVo": {"simple":"hello", "cyrillic":"Привет, мир!", "emoji":"😀🚀🔥"},
              "Int64Vo": {"small":42, "large":9223372036854775807, "nullable":null},
              "BoolVo": {"flagTrue":true, "flagFalse":false},
              "GuidVo": {"id":"a1a1a1a1-b2b2-c3c3-d4d4-e5e5e5e5e5e5", "optionalId":null},
              "CollectionVo": {"items":["one","two","three"], "child":{"name":"inner", "depth":7}},
              "DictionaryVo": {"map":{"key1":"value1", "ключ2":"значение2"}}
            }
            """;
        using var expected = JsonDocument.Parse(full ? fullPayload : "{}");
        using var actual = JsonDocument.Parse(wire.GetProperty("changedValueObjectsJson").GetString()!);
        Require(Matches(expected.RootElement, actual.RootElement));
    }

    static bool Matches(JsonElement expected, JsonElement actual)
    {
        if (actual.ValueKind != expected.ValueKind) return false;
        switch (expected.ValueKind)
        {
            case JsonValueKind.Object:
                var fields = expected.EnumerateObject().ToDictionary(p => p.Name, p => p.Value, StringComparer.Ordinal);
                // Consume each name once: unknown, duplicate and missing keys all fail.
                foreach (var p in actual.EnumerateObject())
                    if (!fields.Remove(p.Name, out var value) || !Matches(value, p.Value)) return false;
                return fields.Count == 0;
            case JsonValueKind.Array:
                return expected.GetArrayLength() == actual.GetArrayLength()
                    && expected.EnumerateArray().Select((v, i) => Matches(v, actual[i])).All(match => match);
            case JsonValueKind.Number:
                return expected.GetInt64() == actual.GetInt64();
            case JsonValueKind.String:
                return expected.GetString() == actual.GetString();
            default:
                return true; // True, False and Null are distinct kinds.
        }
    }

    static void Require(bool condition)
    {
        if (!condition) throw new InvalidDataException();
    }
}

sealed class SerializationTestContext : IBoundedContext { }
sealed class TestContextDescription : IBoundedContextDescription
{
    public string ContextName => "TestBc";
    public int MicroserviceVersion => 1;
}

sealed record StringVo(string Simple, string Cyrillic, string Emoji) : IValueObject;
sealed record Int64Vo(long Small, long Large, long? Nullable) : IValueObject;
sealed record BoolVo(bool FlagTrue, bool FlagFalse) : IValueObject;
sealed record GuidVo(Guid Id, Guid? OptionalId) : IValueObject;
sealed record NestedChild(string Name, int Depth) : IValueObject;
sealed record CollectionVo(List<string> Items, NestedChild? Child) : IValueObject;
sealed record DictionaryVo(Dictionary<string, string> Map) : IValueObject;
