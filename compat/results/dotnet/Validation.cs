using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using DigiTFactory.Libraries.SeedWorks.Invariants;
using DigiTFactory.Libraries.SeedWorks.Operations;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Data = DigiTFactory.Libraries.SeedWorks.Invariants.BusinessOperationData<ResultContext, Model>;

static class Validation
{
    // Exercise the protected constructor from a separate assembly, not AggregateOperation's staged API.
    sealed class Checks<T>(Data data, params IBusinessOperationSpecification<ResultContext, Model, T>[] rules)
        : BusinessOperationValidator<ResultContext, Model, T>(data, rules) { }

    sealed class Trace(Model old, Model next)
    {
        public Data Input { get; } = Data.Commit<ResultContext, Model>(old, next);
        public string Calls { get; private set; } = "";

        public void Visit(Data data, string name)
        {
            Check(ReferenceEquals(data, Input) && ReferenceEquals(data.Aggregate, old) &&
                  ReferenceEquals(data.Model, next) && data.Aggregate.Version == 42 && data.Model.Version == 93,
                "operation inputs");
            var delta = data.GetValueObjects();
            Check(delta.Count == 1 && delta["n"] is Number(23) && ReferenceEquals(delta["n"], next.Invariants["n"]),
                "operation delta");
            Calls += name;
        }
    }

    class Rule<T>(Trace trace, string name, bool pass, string? reason, T result)
        : IBusinessOperationSpecification<ResultContext, Model, T>
    {
        public int ReasonReads { get; private set; }
        public int ResultReads { get; private set; }
        public bool Reads(int count) => ReasonReads == count && ResultReads == count;

        public bool IsSatisfiedBy(Data data)
        {
            trace.Visit(data, name);
            return pass;
        }

        // A null key is intentional: it must be rejected only when materializing a failed rule.
        public string Reason { get { ReasonReads++; return reason!; } }
        public T DomainResult { get { ResultReads++; return result; } }
    }

    sealed class Validator(Trace trace, string name, bool pass, string? reason, int result)
        : Rule<int>(trace, name, pass, reason, result), IBusinessOperationValidator<ResultContext, Model, int> { }

    sealed class Assertion(Trace trace, string name, bool pass, string? reason, int result)
        : Rule<int>(trace, name, pass, reason, result), IBusinessOperationAssertion<ResultContext, Model, int> { }

    sealed class Operation(Model allowed, string name) : IBusinessOperationValidator<ResultContext>
    {
        public string Name => name;
        public bool ValidateModel(IAnemicModel<ResultContext> model) => ReferenceEquals(model, allowed);
    }

    sealed class Entity(Model allowed) : IBusinessEntityValidator<ResultContext>
    {
        public bool ValidateModel(IAnemicModel<ResultContext> model) => ReferenceEquals(model, allowed);
    }

    static void Check(bool condition, string stage)
    {
        if (!condition) throw new InvalidDataException($"Unexpected validation behavior: {stage}");
    }

    static string Rejection<T>(Action action) where T : ArgumentException
    {
        try { action(); }
        catch (T error) when (error.GetType() == typeof(T)) { return "rejected"; }
        throw new InvalidDataException($"Expected {typeof(T).Name}");
    }

    static string Bool(bool value) => value ? "true" : "false";
    static string Pairs<T>(IDictionary<string, T> reasons) =>
        string.Join("|", reasons.Select(item => $"{item.Key}={item.Value}"));

    static void Passed(Model old, Model next)
    {
        var trace = new Trace(old, next);
        var empty = new Checks<int>(trace.Input);
        Console.WriteLine($"empty|{Bool(empty.Result)}|{empty.GetFailedValidatorsReasons().Count}");

        var a = new Validator(trace, "a", true, null, -7);
        var b = new Assertion(trace, "b", true, "b", 42);
        var passed = new Checks<int>(trace.Input, a, b);
        Check(trace.Calls == "ab", "passed constructor");
        var result = passed.Result;
        var reasons = passed.GetFailedValidatorsReasons();
        Check(a.Reads(0) && b.Reads(0), "passed getters");
        Console.WriteLine($"passed|{Bool(result)}|{trace.Calls}|{reasons.Count}");
    }

    static void Mixed(Model old, Model next)
    {
        var trace = new Trace(old, next);
        var a = new Validator(trace, "a", false, "a", -7);
        var b = new Validator(trace, "b", true, null, 0);
        var c = new Assertion(trace, "c", false, "c", 42);
        var mixed = new Checks<int>(trace.Input, a, b, c);
        Check(trace.Calls == "abc", "mixed constructor");
        var result = mixed.Result;
        Check(a.Reads(0) && b.Reads(0) && c.Reads(0), "deferred getters");
        var first = mixed.GetFailedValidatorsReasons();
        Check(a.Reads(1) && b.Reads(0) && c.Reads(1), "first lookup");
        Console.WriteLine($"mixed|{Bool(result)}|{trace.Calls}|{Pairs(first)}");
        var again = mixed.GetFailedValidatorsReasons();
        Check(again.SequenceEqual(first) && a.Reads(2) && b.Reads(0) && c.Reads(2), "second lookup");
        Console.WriteLine($"again|{trace.Calls}|{a.ReasonReads}|{a.ResultReads}");
    }

    static void DuplicateRule(Model old, Model next)
    {
        var trace = new Trace(old, next);
        var a = new Validator(trace, "a", false, "a", -7);
        var b = new Assertion(trace, "b", false, "b", 42);
        var status = Rejection<ArgumentException>(() => new Checks<int>(trace.Input, a, a, b));
        Check(trace.Calls == "aa" && a.Reads(0) && b.Reads(0), "duplicate rule constructor");
        Console.WriteLine($"duplicate-rule|{trace.Calls}|{status}");
    }

    static void InvalidReasons(Model old, Model next)
    {
        var trace = new Trace(old, next);
        var a = new Validator(trace, "a", false, "same", -7);
        var b = new Assertion(trace, "b", false, "same", 42);
        var duplicate = new Checks<int>(trace.Input, a, b);
        Check(trace.Calls == "ab" && !duplicate.Result && a.Reads(0) && b.Reads(0), "duplicate reason constructor");
        var status = Rejection<ArgumentException>(() => duplicate.GetFailedValidatorsReasons());
        Check(a.Reads(1) && b.Reads(1), "duplicate reason lookup");
        Console.WriteLine($"duplicate-reason|{trace.Calls}|{status}");

        var missing = new Validator(trace, "c", false, null, -7);
        var invalid = new Checks<int>(trace.Input, missing);
        Check(trace.Calls == "abc" && !invalid.Result && missing.Reads(0), "null reason constructor");
        Rejection<ArgumentNullException>(() => invalid.GetFailedValidatorsReasons());
        Check(trace.Calls == "abc" && missing.Reads(1), "null reason lookup");
    }

    static void Outcome(Model old, Model next)
    {
        var trace = new Trace(old, next);
        var warning = new Rule<DomainOperationResultEnum>(trace, "a", false, "warning", DomainOperationResultEnum.WithWarnings);
        var stop = new Rule<DomainOperationResultEnum>(trace, "b", false, "stop", DomainOperationResultEnum.Exception);
        var outcome = new Checks<DomainOperationResultEnum>(trace.Input, warning, stop);
        Check(trace.Calls == "ab" && warning.Reads(0) && stop.Reads(0), "enum constructor");
        Console.WriteLine($"outcome|{Bool(outcome.Result)}|{Pairs(outcome.GetFailedValidatorsReasons())}");
        Check(trace.Calls == "ab" && warning.Reads(1) && stop.Reads(1), "enum lookup");
    }

    public static void Print(Model old, Model next)
    {
        Passed(old, next);
        Mixed(old, next);
        DuplicateRule(old, next);
        InvalidReasons(old, next);
        Outcome(old, next);

        IBusinessOperationValidator<ResultContext> operation = new Operation(old, next.CommandName);
        IBusinessEntityValidator<ResultContext> entity = new Entity(next);
        string Test(IValidator<ResultContext> validator) =>
            $"{Bool(validator.ValidateModel(old))}|{Bool(validator.ValidateModel(next))}";
        Console.WriteLine($"unary|{operation.Name}|{Test(operation)}|{Test(entity)}");
    }
}
