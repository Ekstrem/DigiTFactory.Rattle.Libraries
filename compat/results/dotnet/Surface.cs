using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;

// Read the actual build outputs without loading provider dependencies into
// the SeedWorks test host. The SimpleName comes from the PE, not its path.
static class Surface
{
    public static void Print(string path)
    {
        using var file = File.OpenRead(path);
        using var image = new PEReader(file);
        var metadata = image.GetMetadataReader();
        var assembly = metadata.GetString(metadata.GetAssemblyDefinition().Name);
        foreach (var handle in metadata.TypeDefinitions)
        {
            var type = metadata.GetTypeDefinition(handle);
            var visibility = type.Attributes & TypeAttributes.VisibilityMask;
            if (visibility == TypeAttributes.NestedPublic)
                throw new InvalidDataException($"Review nested public declaration in {assembly}");
            if (visibility != TypeAttributes.Public) continue;
            var name = metadata.GetString(type.Namespace) + "." + metadata.GetString(type.Name);
            var methods = type.GetMethods().Count(m =>
                (metadata.GetMethodDefinition(m).Attributes & MethodAttributes.MemberAccessMask) == MethodAttributes.Public);
            var fields = type.GetFields().Count(f =>
                (metadata.GetFieldDefinition(f).Attributes & FieldAttributes.FieldAccessMask) == FieldAttributes.Public);
            Console.WriteLine($"{assembly}\t{name}\t{methods}\t{fields}");
        }
    }
}
