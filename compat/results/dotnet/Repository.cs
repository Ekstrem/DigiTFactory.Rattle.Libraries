using System;
using System.Collections.Generic;
using System.Data;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using DigiTFactory.Libraries.Dal;
using DigiTFactory.Libraries.SeedWorks.Definition;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns;
using DigiTFactory.Libraries.SeedWorks.TacticalPatterns.Repository;
using IsolationLevel = System.Transactions.IsolationLevel;

static class Repository
{
    static void Check(bool condition, string field)
    {
        if (!condition) throw new InvalidDataException($"Unexpected repository contract: {field}");
    }

    static void CheckEnum<T>(params string[] names) where T : struct, Enum
    {
        Check(typeof(T).IsPublic && Enum.GetUnderlyingType(typeof(T)) == typeof(int) &&
              Enum.GetNames<T>().SequenceEqual(names) &&
              Enum.GetValues<T>().Select(value => Convert.ToInt32(value)).SequenceEqual(Enumerable.Range(0, names.Length)),
            typeof(T).Name);
    }

    // Metadata only: these interfaces don't implement CRUD, SQL or a transaction manager.
    static void Interface(Type type, int methods, int getters = 0)
    {
        // Each read-only property contributes both a PropertyInfo and a getter MethodInfo.
        Check(type.IsPublic && type.IsInterface && type.GetInterfaces().Length == 0 &&
              type.GetMembers().Length == methods + 2 * getters, type.Name);
    }

    static void Generic(Type parameter, string name, GenericParameterAttributes attributes, params Type[] constraints)
    {
        Check(parameter.Name == name && parameter.GenericParameterAttributes == attributes &&
              parameter.GetGenericParameterConstraints().SequenceEqual(constraints), $"{parameter.DeclaringType}.{name}");
    }

    static Type ModelType(Type type, GenericParameterAttributes variance = GenericParameterAttributes.None)
    {
        var args = type.GetGenericArguments();
        Generic(args[0], "TBoundedContext", GenericParameterAttributes.None, typeof(IBoundedContext));
        Generic(args[1], "TModel", variance, typeof(AnemicModel<>).MakeGenericType(args[0]));
        return args[1];
    }

    readonly record struct Parameter(string Name, Type Type, bool Optional = false, object? Default = null, bool Params = false);
    static readonly Parameter Token = new("cancellationToken", typeof(CancellationToken), Optional: true);
    static readonly Parameter SqlParameters = new("parameters", typeof(IDbDataParameter[]), Params: true);

    static MethodInfo Find(Type type, string name) => type.GetMethod(name) ??
        throw new InvalidDataException($"Missing {type.Name}.{name}");

    static void Signature(MethodInfo method, Type result, params Parameter[] expected)
    {
        var parameters = method.GetParameters();
        Check(method.IsAbstract && !method.IsStatic && !method.IsSpecialName && method.ReturnType == result &&
              parameters.Length == expected.Length, method.Name);
        foreach (var (actual, wanted) in parameters.Zip(expected))
        {
            Check(actual.Name == wanted.Name && actual.ParameterType == wanted.Type &&
                  actual.IsDefined(typeof(ParamArrayAttribute)) == wanted.Params && actual.IsOptional == wanted.Optional &&
                  actual.HasDefaultValue == wanted.Optional && (!wanted.Optional || Equals(actual.DefaultValue, wanted.Default)),
                $"{method.Name}.{wanted.Name}");
        }
    }

    static void Method(Type type, string name, Type result, params Parameter[] parameters)
    {
        var method = Find(type, name);
        Check(!method.IsGenericMethod, name);
        Signature(method, result, parameters);
    }

    static void Getter(Type type, string name, Type result)
    {
        var property = type.GetProperty(name);
        Check(property is { CanWrite: false, GetMethod: { IsAbstract: true, IsPublic: true, IsStatic: false } } &&
              property.PropertyType == result && property.GetIndexParameters().Length == 0, name);
    }

    static void SqlResult(string name, string sqlName, bool list = false, bool reference = true)
    {
        var method = Find(typeof(ISqlProgrammability), name);
        var result = method.GetGenericArguments().Single();
        Generic(result, "TResult", reference ? GenericParameterAttributes.ReferenceTypeConstraint : GenericParameterAttributes.None);
        var value = list ? typeof(IReadOnlyList<>).MakeGenericType(result) : result;
        Signature(method, typeof(Task<>).MakeGenericType(value), new Parameter(sqlName, typeof(string)), SqlParameters);
    }

    static void Contracts()
    {
        var command = typeof(ICommandRepository<,>);
        Interface(command, 3);
        var entity = new Parameter("entity", ModelType(command, GenericParameterAttributes.Contravariant));
        Method(command, "Add", typeof(void), entity);
        Method(command, "Update", typeof(void), entity);
        Method(command, "Delete", typeof(void), entity);

        var query = typeof(IQueryRepository<,>);
        Interface(query, 4);
        var model = ModelType(query);
        Method(query, "GetQueryable", typeof(IQueryable<>).MakeGenericType(model));
        Method(query, "Get", typeof(IEnumerable<>).MakeGenericType(model), new Parameter("page", typeof(IPaging)));
        Method(query, "Count", typeof(long));
        Method(query, "CountAsync", typeof(Task<long>), Token);

        var transaction = typeof(ITransaction);
        Interface(transaction, 5);
        Method(transaction, "Begin", typeof(IDisposable));
        Method(transaction, "BeginAsync", typeof(Task<IDisposable>), Token);
        Method(transaction, "Commit", typeof(void));
        Method(transaction, "RollBack", typeof(void));
        Method(transaction, "SetIsolationLevel", typeof(void),
            new Parameter("isolationLevel", typeof(IsolationLevel), Optional: true, Default: IsolationLevel.ReadCommitted));
        CheckEnum<IsolationLevel>("Serializable", "RepeatableRead", "ReadCommitted", "ReadUncommitted", "Snapshot", "Chaos", "Unspecified");

        var sql = typeof(ISqlProgrammability);
        Interface(sql, 5);
        SqlResult("ExecScalarFunc", "sqlFuncName", reference: false);
        SqlResult("ExecTableFunc", "sqlFuncName", list: true);
        Method(sql, "ExecStoredProc", typeof(Task), new Parameter("sqlProcName", typeof(string)), SqlParameters);
        SqlResult("ExecStoredProcList", "sqlProcName", list: true);
        SqlResult("ExecStoredProcSingle", "sqlProcName");

        var work = typeof(IUnitOfWork<,>);
        Interface(work, 2, getters: 4);
        ModelType(work);
        Getter(work, "CommandRepository", command.MakeGenericType(work.GetGenericArguments()));
        Getter(work, "QueryRepository", query.MakeGenericType(work.GetGenericArguments()));
        Getter(work, "Programmability", sql);
        Getter(work, "TransactionManager", transaction);
        Method(work, "Save", typeof(int));
        Method(work, "SaveAsync", typeof(Task<int>), Token);
    }

    // Only the synchronous ToSingle extension runs, over LINQ to Objects, never an EF provider.
    static string Read(SingleReadMode? mode, params int?[] items)
    {
        var query = items.AsQueryable();
        var multiple = items.Length > 1 && mode.GetValueOrDefault() == SingleReadMode.Single;
        try
        {
            var value = mode.HasValue ? query.ToSingle(mode.Value) : query.ToSingle();
            Check(!multiple, "Single accepted multiple results");
            return value?.ToString(CultureInfo.InvariantCulture) ?? "none";
        }
        catch (InvalidOperationException error) when (multiple && error.GetType() == typeof(InvalidOperationException))
        {
            return "multiple";
        }
    }

    static void PrintMode(SingleReadMode? mode)
    {
        var effective = mode.GetValueOrDefault();
        var kind = mode.HasValue ? "read" : "default";
        Console.WriteLine($"{kind}|{(int)effective}|{effective}|{Read(mode)}|{Read(mode, 17)}|{Read(mode, 23, 7, 93, 42)}");
    }

    static void Invalid(int tag)
    {
        var mode = (SingleReadMode)tag;
        try { _ = new int?[] { 17 }.AsQueryable().ToSingle(mode); }
        catch (ArgumentOutOfRangeException error) when (error.GetType() == typeof(ArgumentOutOfRangeException) &&
            error.ParamName == "mode" && Equals(error.ActualValue, mode))
        {
            Console.WriteLine($"invalid|{tag.ToString(CultureInfo.InvariantCulture)}|out-of-range");
            return;
        }
        throw new InvalidDataException($"Accepted invalid SingleReadMode {tag}");
    }

    public static void Print()
    {
        Contracts();
        CheckEnum<SingleReadMode>("Single", "First", "Last");
        var modes = Enum.GetValues<SingleReadMode>();
        var empty = Array.Empty<int>().AsQueryable();
        Check(empty.ToSingle() == 0 && modes.All(mode => empty.ToSingle(mode) == 0), "default(int)");
        foreach (var mode in modes) PrintMode(mode);
        PrintMode(null);
        Invalid(-1);
        Invalid(3);
    }
}
