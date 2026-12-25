using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Invariants;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;

sealed class ResultContext : IBoundedContext { }
sealed record Number(int Value) : IValueObject;

sealed record Model(Guid Id, long Version, Guid CorrelationToken, string CommandName, string SubjectName,
    IDictionary<string, IValueObject> Invariants) : IAnemicModel<ResultContext>
{
    public IDictionary<string, IValueObject> GetValueObjects() => Invariants;
}

static class Program
{
    const string Positions = "abcd";
    static Guid Key(byte value) => new(Enumerable.Repeat(value, 16).ToArray());
    static IDictionary<string, IValueObject> Values(int n) => new ReadOnlyDictionary<string, IValueObject>(
        new Dictionary<string, IValueObject> { ["n"] = new Number(n), ["keep"] = new Number(7) });

    static readonly Model Old = new(Key(1), 42, Key(3), "Previous", "prior", Values(17));
    static readonly Model Next = new(Key(1), 93, Key(2), "Set", "actor", Values(23));

    // Sequential test instrumentation: ValidateState<T>() constructs parameterless assertions.
    static string code = "";
    static string calls = "";

    static void Check(bool condition, string field)
    {
        if (!condition) throw new InvalidDataException($"{code}: unexpected {field} (calls: {calls})");
    }

    static void CheckInputs(BusinessOperationData<ResultContext, Model> data)
    {
        Check(ReferenceEquals(data.Aggregate, Old) && ReferenceEquals(data.Model, Next), "model identities");
        Check(Old.Id == Key(1) && Old.Version == 42 && Old.CorrelationToken == Key(3) &&
              Old.CommandName == "Previous" && Old.SubjectName == "prior", "original metadata");
        Check(Next.Id == Key(1) && Next.Version == 93 && Next.CorrelationToken == Key(2) &&
              Next.CommandName == "Set" && Next.SubjectName == "actor", "candidate metadata");
        Check(Old.Invariants.Count == 2 && Old.Invariants["n"] is Number(17) && Old.Invariants["keep"] is Number(7),
            "original values");
        Check(Next.Invariants.Count == 2 && Next.Invariants["n"] is Number(23) && Next.Invariants["keep"] is Number(7),
            "candidate values");
    }

    abstract class Rule(int position) : IBusinessOperationSpecification<ResultContext, Model>
    {
        public string Reason => Positions[position].ToString();
        public DomainOperationResultEnum DomainResult => code[position] switch
        {
            'P' or 'E' => DomainOperationResultEnum.Exception,
            'W' => DomainOperationResultEnum.WithWarnings,
            'X' => DomainOperationResultEnum.Success, // deliberately invalid when the predicate is false
            _ => throw new InvalidDataException(code)
        };

        public bool IsSatisfiedBy(BusinessOperationData<ResultContext, Model> data)
        {
            CheckInputs(data);
            Check(calls.Length == position, "predicate order or repetition");
            calls += Reason;
            return code[position] == 'P';
        }
    }

    sealed class Validator(int position) : Rule(position), IBusinessOperationValidator<ResultContext, Model> { }
    sealed class FirstState() : Rule(2), IBusinessOperationAssertion<ResultContext, Model> { }
    sealed class SecondState() : Rule(3), IBusinessOperationAssertion<ResultContext, Model> { }

    static AggregateResult<ResultContext, Model> Evaluate(string combination)
    {
        code = combination;
        calls = "";
        var operation = AggregateOperation<ResultContext>.Commit(Old, Next)
            .ValidateCommand(new Validator(0)).ValidateCommand(new Validator(1))
            .ValidateState<FirstState>().ValidateState<SecondState>();
        Check(calls.Length == 0, "eager evaluation");
        return operation.ToAggregateResult();
    }

    static void RejectFalseSuccess(string combination, string expectedCalls)
    {
        try { Evaluate(combination); }
        catch (InvalidOperationException ex) when (ex.Message.Contains("QG-018", StringComparison.Ordinal))
        {
            Check(calls == expectedCalls, "invalid specification stage");
            return;
        }
        throw new InvalidDataException($"{combination}: failed specification declared Success without throwing");
    }

    internal static char Symbol(DomainOperationResultEnum outcome) => outcome switch
    {
        DomainOperationResultEnum.Success => 'S',
        DomainOperationResultEnum.WithWarnings => 'W',
        DomainOperationResultEnum.Exception => 'E',
        _ => throw new InvalidDataException(code)
    };

    internal static string EventSummary<T>(AggregateResult<ResultContext, T> result, string[] reasons)
        where T : IAnemicModel<ResultContext>
    {
        if (result.Result == DomainOperationResultEnum.Exception)
        {
            Check(result is AggregateResultException<ResultContext, T> &&
                  result is not IPublishableAggregateResult<ResultContext, T>, "publishable failure");
            try { _ = result.Event; }
            catch (InvalidOperationException ex) when (ex.Message.Contains("QG-021", StringComparison.Ordinal))
            {
                return "-";
            }
            throw new InvalidDataException($"{code}: Exception exposed an event");
        }

        if (result is not IPublishableAggregateResult<ResultContext, T> publishable)
            throw new InvalidDataException($"{code}: missing publishable result");
        var ev = publishable.Event;
        var before = result.BusinessOperationData.Aggregate;
        var candidate = result.BusinessOperationData.Model;
        Check(ev is DomainEvent<ResultContext> { BoundedContext: "ResultContext" } &&
              ev.ContextName == "ResultContext" && ev.MicroserviceVersion == 1, "event context");
        Check(ev.Id == before.Id && ev.Version == before.Version && ev.CorrelationToken == candidate.CorrelationToken, "event key");
        Check(ev.Command.CorrelationToken == candidate.CorrelationToken && ev.Command.CommandName == candidate.CommandName &&
              ev.Command.SubjectName == candidate.SubjectName && ev.Command.Version == candidate.Version, "event command");
        Check(ev.Result == result.Result && ev.Reason == (reasons.FirstOrDefault() ?? ""), "event outcome");
        Check(ReferenceEquals(before, candidate) ? ev.ChangedValueObjects.Count == 0 :
            ev.ChangedValueObjects.Count == 1 && ev.ChangedValueObjects["n"] is Number(23), "event delta");
        return $"{ev.Version}:{ev.Command.Version}:{Symbol(ev.Result)}:{ev.Reason}";
    }

    static void Run(string combination)
    {
        var result = Evaluate(combination);
        CheckInputs(result.BusinessOperationData);
        var executed = code[..2].Contains('E') ? code[..2] : code;
        var expected = executed.Contains('E') ? 'E' : executed.Contains('W') ? 'W' : 'S';
        var actual = Symbol(result.Result);
        Check(actual == expected, "result precedence");
        var reasons = result.Reason.ToArray();
        Check(reasons.SequenceEqual(Positions.Where((_, i) => i < executed.Length && executed[i] == expected)
            .Select(letter => letter.ToString())), "ordered reasons");
        var summary = EventSummary(result, reasons);
        Check(calls == Positions[..executed.Length], "final call trace");
        Console.WriteLine($"{code}|{calls}|{actual}|{string.Concat(reasons)}|{summary}");
    }

    static void Main(string[] args)
    {
        if (args is ["--keys"])
        {
            Keys.Print();
            return;
        }
        if (args is ["--validation"])
        {
            Validation.Print(Old, Next);
            return;
        }
        if (args is ["--repository"])
        {
            Repository.Print();
            return;
        }
        if (args is ["--legacy"])
        {
            Legacy.Print(Old, Next);
            return;
        }
        if (args.Length != 0)
        {
            if (args[0] != "--surface" || args.Length != 7) throw new ArgumentException("Expected six source assemblies");
            foreach (var path in args.Skip(1)) Surface.Print(path);
            return;
        }
        var context = BoundedContext<ResultContext>.GetInfo();
        Check(context.ContextName == "ResultContext" && context.MicroserviceVersion == 1, "bounded context");
        RejectFalseSuccess("XPPP", "a");
        RejectFalseSuccess("PPXP", "abc");
        foreach (char a in "PWE")
        foreach (char b in "PWE")
        foreach (char c in "PWE")
        foreach (char d in "PWE")
            Run($"{a}{b}{c}{d}");
    }
}
