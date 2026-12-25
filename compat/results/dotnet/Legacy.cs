using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using DigiTFactory.Libraries.SeedWorks.Events;
using DigiTFactory.Libraries.SeedWorks.Invariants;
using DigiTFactory.Libraries.SeedWorks.Result;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using Data = DigiTFactory.Libraries.SeedWorks.Invariants.BusinessOperationData<ResultContext, Model>;
using Spec = DigiTFactory.Libraries.SeedWorks.Invariants.IBusinessOperationSpecification<ResultContext, Model>;
using Input = DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IAnemicModel<ResultContext>;
using Operation = DigiTFactory.Libraries.SeedWorks.TacticalPatterns.IAggregateBusinessOperation<ResultContext>;

static class Legacy
{
    static void Check(bool condition, string field)
    {
        if (!condition) throw new InvalidDataException($"Unexpected legacy behavior: {field}");
    }

    sealed class Trace(Data input)
    {
        public string Calls = "";
        public void Visit(Data actual, string name)
        {
            Check(ReferenceEquals(actual, input), "specification input");
            Calls += name;
        }
    }

    class Rule(Trace trace, string name, char code) : Spec
    {
        public string Reason => name;
        public DomainOperationResultEnum DomainResult => code switch
        {
            'W' => DomainOperationResultEnum.WithWarnings,
            'E' => DomainOperationResultEnum.Exception,
            'X' => DomainOperationResultEnum.Success,
            _ => throw new InvalidDataException("Read the outcome of a passing rule")
        };

        public bool IsSatisfiedBy(Data data)
        {
            trace.Visit(data, name);
            return code == 'P';
        }
    }

    sealed class Validator(Trace trace, string name, char code)
        : Rule(trace, name, code), IBusinessOperationValidator<ResultContext, Model> { }
    sealed class Assertion(Trace trace, string name, char code)
        : Rule(trace, name, code), IBusinessOperationAssertion<ResultContext, Model> { }
    sealed class Dual(Trace trace) : Rule(trace, "z", 'W'), IBusinessOperationValidator<ResultContext, Model>,
        IBusinessOperationAssertion<ResultContext, Model> { }

    static string Rejected(Trace trace, Action evaluate, bool empty = false)
    {
        try { evaluate(); }
        catch (ArgumentException error) when (error.GetType() == typeof(ArgumentException) &&
            error.ParamName == "specifications" && error.Message.Contains("QG-017", StringComparison.Ordinal) == empty)
        {
            Check(trace.Calls == "", "evaluated a malformed specification list");
            return "rejected";
        }
        throw new InvalidDataException("Expected ValidateCommand to reject specifications");
    }

    // Not part of the shared table: runtime role discovery and invalid CLR inputs.
    static void DotNetOnly(Data data, Trace trace)
    {
        var a = new Validator(trace, "a", 'P');
        var neither = new Rule(trace, "n", 'P');
        var dual = new Dual(trace);
        Rejected(trace, () => data.ValidateCommand((Spec[])null!), empty: true);
        Rejected(trace, () => data.ValidateCommand(a, null!));
        Rejected(trace, () => data.ValidateCommand(a, neither));
        Rejected(trace, () => data.ValidateCommand(dual));

        // The source compares total role count to array length. A dual role
        // compensates for a missing one, running twice and skipping the other.
        var compensated = data.ValidateCommand(dual, neither);
        Check(compensated.Result == DomainOperationResultEnum.WithWarnings &&
              compensated.Reason.SequenceEqual(new[] { "z", "z" }) && trace.Calls == "zz", "compensating roles");

        trace.Calls = "";
        try { data.ValidateCommand(new Assertion(trace, "x", 'X'), a); }
        catch (InvalidOperationException error) when (error.Message.Contains("QG-018", StringComparison.Ordinal))
        {
            Check(trace.Calls == "ax", "failed specification declared Success");
            return;
        }
        throw new InvalidDataException("Accepted a failed specification declaring Success");
    }

    static void Specifications(Data data)
    {
        var trace = new Trace(data);
        void Probe(string name, params Spec[] rules)
        {
            var result = data.ValidateCommand(rules);
            var calls = trace.Calls;
            var reasons = result.Reason.ToArray();
            var summary = Program.EventSummary(result, reasons);
            var delta = result.ChangeValueObjects;
            Check(ReferenceEquals(result.BusinessOperationData, data) && delta.Count == 1 && delta["n"] is Number(23), name);
            Check(trace.Calls == calls && reasons.All(reason => reason.Length == 1), "repeated evaluation or joined reasons");
            Console.WriteLine($"{name}|{calls}|{Program.Symbol(result.Result)}|{string.Concat(reasons)}|{summary}");
            trace.Calls = "";
        }

        var a = new Validator(trace, "a", 'W');
        var b = new Validator(trace, "b", 'W');
        var c = new Assertion(trace, "c", 'W');
        var d = new Assertion(trace, "d", 'W');
        var stopC = new Assertion(trace, "c", 'E');
        var stopD = new Assertion(trace, "d", 'E');
        Probe("validators", new Validator(trace, "a", 'P'), new Validator(trace, "b", 'P'));
        Probe("assertions", c, d);
        Probe("mixed", d, b, c, a);
        Probe("blocked", stopC, new Validator(trace, "a", 'E'), stopD, b);
        Probe("state-error", stopC, a, stopD, new Validator(trace, "b", 'P'));
        Probe("repeat", c, a, a, c);
        Console.WriteLine($"empty|{Rejected(trace, () => data.ValidateCommand(), empty: true)}");
        DotNetOnly(data, trace);
    }

    sealed class ModelCheck(Model? allowed, string? name) : IBusinessOperationValidator<ResultContext>
    {
        public int Calls { get; private set; }
        public int Reads { get; private set; }
        public Input? Last { get; private set; }
        public string Name
        {
            get
            {
                Check(Last != null && !ReferenceEquals(Last, allowed), "read Name before failure");
                Reads++;
                return name!;
            }
        }

        public bool ValidateModel(Input model)
        {
            Calls++;
            Last = model;
            return ReferenceEquals(model, allowed);
        }
    }

    sealed class Entity : IBusinessEntityValidator<ResultContext>
    {
        public bool ValidateModel(Input model) => throw new InvalidDataException("Unexpected entity validation");
    }

    sealed class Scope(IReadOnlyDictionary<string, Operation> operations) : IBoundedContextScope<ResultContext>
    {
        public int OperationReads { get; private set; }
        public int ValidatorReads { get; private set; }
        public IReadOnlyDictionary<string, Operation> Operations { get { OperationReads++; return operations; } }
        public IReadOnlyList<IBusinessEntityValidator<ResultContext>> Validators
        {
            get { ValidatorReads++; return new[] { new Entity() }; }
        }
    }

    sealed class ValidatedOperation(ModelCheck? validator)
        : AggregateBusinessOperation<ValidatedOperation, ResultContext>(validator!) { }

    sealed class Custom(Model old, Model next, CommandToAggregate expected, Scope other)
        : IAggregateBusinessOperation<ResultContext>
    {
        public int Calls { get; private set; }
        public AggregateResult<ResultContext, Input> Handle(Input model, CommandToAggregate command,
            IBoundedContextScope<ResultContext> scope)
        {
            Calls++;
            Check(ReferenceEquals(model, old) && ReferenceEquals(command, expected) && ReferenceEquals(scope, other),
                "custom arguments");
            var data = BusinessOperationData<ResultContext, Input>.Commit<ResultContext, Input>(model, next);
            return new AggregateResultSuccess<ResultContext, Input>(data);
        }
    }

    static void PrintResult(string name, int calls, AggregateResult<ResultContext, Input> result, Model before, Model candidate)
    {
        var data = result.BusinessOperationData;
        Check(ReferenceEquals(data.Aggregate, before) && ReferenceEquals(data.Model, candidate), "Handle inputs");
        var delta = result.ChangeValueObjects;
        Check(ReferenceEquals(before, candidate) ? delta.Count == 0 : delta.Count == 1 && delta["n"] is Number(23), "Handle delta");
        var reasons = result.Reason.ToArray();
        var summary = Program.EventSummary(result, reasons);
        Console.WriteLine($"{name}|{calls}|{data.Aggregate.Version}:{data.Model.Version}|{delta.Count}|" +
            $"{Program.Symbol(result.Result)}|{reasons.SingleOrDefault()}|{summary}");
    }

    static void Dispatch(Model old, Model next)
    {
        var other = new Scope(new Dictionary<string, Operation>());
        var command = CommandToAggregate.Commit(next.CorrelationToken, next.CommandName, next.SubjectName, next.Version);
        var custom = new Custom(old, next, command, other);
        var gate = new ModelCheck(next, "Gate");
        var blank = new ModelCheck(null, "");
        var operations = new Dictionary<string, Operation>
        {
            ["free"] = new ValidatedOperation(null), ["gate"] = new ValidatedOperation(gate),
            ["blank"] = new ValidatedOperation(blank), ["custom"] = custom
        };
        var scope = new Scope(operations);
        var aggregate = Aggregate<ResultContext>.CreateInstance(old, scope);
        Check(ReferenceEquals(aggregate.Operations, operations) && ReferenceEquals(aggregate.Operations["gate"], operations["gate"]),
            "scope operation identity");
        var lookup = aggregate.Operations.TryGetValue("missing", out _) ? "found" : "missing";
        Console.WriteLine($"scope|{aggregate.Operations.Count}|{scope.Validators.Count}|{lookup}");

        // The base Handle receives conflicting command metadata and a different
        // scope. Its result uses only the supplied model, not the factory model.
        void Run(string name, Operation operation, Model model, ModelCheck? validator, long version)
        {
            var previous = validator?.Calls ?? 0;
            var reads = validator?.Reads ?? 0;
            var ignored = CommandToAggregate.Commit(Guid.Empty, "Unrelated", "external", version);
            var result = operation.Handle(model, ignored, other);
            var calls = (validator?.Calls ?? 0) - previous;
            PrintResult(name, calls, result, model, model);
            if (validator != null)
                Check(ReferenceEquals(validator.Last, model) && validator.Calls == previous + 1 &&
                      validator.Reads == reads + (result.Result == DomainOperationResultEnum.Exception ? 1 : 0), name);
        }

        Run("free", aggregate.Operations["free"], next, null, 111);
        var operation = aggregate.Operations["gate"];
        Run("allowed", operation, next, gate, 222);
        Run("denied", operation, old, gate, 333);
        Run("again", operation, next, gate, 777);
        Run("blank", aggregate.Operations["blank"], next, blank, 444);
        var spaces = new ModelCheck(null, "  ");
        Run("spaces", new ValidatedOperation(spaces), old, spaces, 555);
        var changed = aggregate.Operations["custom"].Handle(old, command, other);
        PrintResult("custom", custom.Calls, changed, old, next);
        Check(scope.OperationReads == 1 && scope.ValidatorReads == 1 && other.OperationReads == 0 && other.ValidatorReads == 0,
            "unexpected scope access");

        // CLR-only: even nulls here do not affect the model decision.
        var missing = new ValidatedOperation(new ModelCheck(null, null)).Handle(old, null!, null!);
        Check(missing.Result == DomainOperationResultEnum.Exception && missing.Reason.Single() == "Model validation failed by unknown",
            "null validator name");
    }

    public static void Print(Model old, Model next)
    {
        Specifications(Data.Commit<ResultContext, Model>(old, next));
        Dispatch(old, next);
    }
}
