using System.Text.Json;
using DigiTFactory.Libraries.SeedWorks.Serialization;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;

// Match the aliases and payload shapes of Examples/ValueObjectSerialization.Tests.
var registry = new ValueObjectTypeRegistry()
    .Register<StringVo>("str").Register<IntVo>("int").Register<BoolVo>("bool");
var cases = new Dictionary<string, Dictionary<string, IValueObject>>
{
    ["empty"] = new(),
    ["mixed"] = new()
    {
        ["Name"] = new StringVo("hello"), ["Count"] = new IntVo(7), ["Flag"] = new BoolVo(true)
    },
    ["unicode"] = new()
    {
        ["Name"] = new StringVo("Привет \"α\"\n🦀"), ["Count"] = new IntVo(-42), ["Flag"] = new BoolVo(false)
    },
    ["limits"] = new()
    {
        ["Min"] = new IntVo(int.MinValue), ["Max"] = new IntVo(int.MaxValue), ["Zero"] = new IntVo(0),
        ["empty"] = new StringVo(""), ["ключ/🦀"] = new StringVo(new string('x', 256)),
        ["flag"] = new BoolVo(false), ["Flag"] = new BoolVo(true)
    }
};

// Only generate historical data here: CLR type resolution is confined to our own records.
// The peer migrates these to the current aliases, not back to assembly-qualified names.
if (args is ["--history"])
{
    var history = new SortedDictionary<string, string>();
    var options = new JsonSerializerOptions();
    options.Converters.Add(new LegacyValueObjectJsonConverter());
    var qualified = ValueObjectSerializerFactory.CreateDefault();
    var current = ValueObjectSerializerFactory.CreateDefault(registry);
    foreach (var (name, values) in cases)
    {
        foreach (var shape in new[] { "Legacy", "Qualified" })
        {
            var wire = shape == "Legacy" ? JsonSerializer.Serialize(values, options) : qualified.Serialize(values);
            var round = current.DeserializeWithLegacy(wire);
            if (round.Count != values.Count || values.Any(pair =>
                !round.TryGetValue(pair.Key, out var value) || !Equals(pair.Value, value)))
                throw new InvalidDataException($"Mismatch in {shape}/{name}");
            history.Add($"{shape}/{name}", wire);
        }
    }
    Console.WriteLine(JsonSerializer.Serialize(history));
    return;
}

// With no arguments emit the source-platform vectors. With a path verify the peer's vectors.
var received = args.Length switch
{
    0 => null,
    1 => JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(args[0]))
        ?? throw new InvalidDataException("Empty vector file"),
    _ => throw new ArgumentException("Expected zero or one path")
};
var vectors = new SortedDictionary<string, string>();
foreach (var format in Enum.GetValues<ValueObjectSerializationFormat>())
{
    var serializer = ValueObjectSerializerFactory.Create(format, registry);
    foreach (var (name, values) in cases)
    {
        var key = $"{format}/{name}";
        var encoded = received is null ? serializer.Serialize(values) : received[key];
        var round = serializer.Deserialize(encoded);
        if (round.Count != values.Count || values.Any(pair =>
            !round.TryGetValue(pair.Key, out var value) || !Equals(pair.Value, value)))
            throw new InvalidDataException($"Mismatch in {key}");
        vectors.Add(key, encoded);
    }
}
if (received is null)
    Console.WriteLine(JsonSerializer.Serialize(vectors, new JsonSerializerOptions { WriteIndented = true }));
else if (received.Count != vectors.Count)
    throw new InvalidDataException("Unexpected vectors");
else
    Console.WriteLine($"{vectors.Count} vectors accepted by SeedWorks");

public sealed record StringVo(string Value) : IValueObject;
public sealed record IntVo(int Value) : IValueObject;
public sealed record BoolVo(bool Value) : IValueObject;
