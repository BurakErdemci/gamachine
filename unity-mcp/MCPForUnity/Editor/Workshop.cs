using System;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using UnityEditor;
using PackageInfo = UnityEditor.PackageManager.PackageInfo;
using UnityEngine;

namespace MCPForUnity.Editor
{
    public static class Workshop
    {
        public static string Add(string name, string folder = null)
        {
            if (name != "SceneProgram" && name != "Tune") return "Available templates: SceneProgram, Tune.";

            string relativeFolder = folder ?? (name == "SceneProgram" ? "Assets/Editor" : "Assets/Scripts");
            relativeFolder = relativeFolder.Replace('\\', '/').TrimEnd('/');
            var segments = relativeFolder.Split('/');
            if (segments[0] != "Assets" || segments.Any(segment =>
                    segment.Length == 0 || segment == "." || segment == ".." || segment.EndsWith(".") ||
                    segment.EndsWith(" ") || segment.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0))
                return "Choose a folder under Assets.";

            string project = Directory.GetParent(Application.dataPath).FullName;
            string destination = project;
            foreach (var segment in segments)
            {
                destination = Path.Combine(destination, segment);
                if ((Directory.Exists(destination) || File.Exists(destination)) &&
                    (File.GetAttributes(destination) & FileAttributes.ReparsePoint) != 0)
                    return "Choose a folder under Assets without a filesystem link.";
            }

            string filename = name + ".cs";
            string assetPath = relativeFolder + "/" + filename;
            string target = Path.Combine(destination, filename);
            var package = PackageInfo.FindForAssembly(typeof(Workshop).Assembly);
            string source = package == null ? null : Path.Combine(package.resolvedPath, "Templates~", filename);
            if (!File.Exists(source)) return $"The {name} template is missing from the MCP for Unity package.";

            string existing = FindTemplate(name, project);
            string status;
            if (existing != null)
            {
                status = ExistingStatus(source, Path.Combine(project, existing), existing);
            }
            else
            {
                Directory.CreateDirectory(destination);
                try
                {
                    File.Copy(source, target, overwrite: false);
                    status = null;
                }
                catch (IOException) when (File.Exists(target))
                {
                    status = ExistingStatus(source, target, assetPath);
                }

                if (status == null)
                {
                    AssetDatabase.ImportAsset(assetPath, ImportAssetOptions.ForceSynchronousImport);
                    status = $"Copied {assetPath}.";
                }
            }

            string example = name == "SceneProgram" ? SceneExample : TuneExample;
            return $"{status} Use execute_code with refresh=true once, then run this example:\n{example}";
        }

        private static string ExistingStatus(string source, string target, string assetPath)
        {
            bool matches = File.ReadAllBytes(source).SequenceEqual(File.ReadAllBytes(target));
            return $"{assetPath} already exists and {(matches ? "matches" : "differs from")} the template.";
        }

        // Match declarations on disk, including renamed scripts that Unity hasn't imported yet.
        // Skip comments and literals so references to the template name are ignored.
        private static readonly Regex SourceTokens = new Regex(
            @"//[^\r\n]*|/\*[\s\S]*?\*/|(?<raw>""{3,})[\s\S]*?\k<raw>(?!"")|@""(?:""""|[^""])*""|""(?:\\.|[^""\\])*""|'(?:\\.|[^'\\])*'|(?<token>@?\w+|[{};<>])",
            RegexOptions.CultureInvariant);

        private static bool DeclaresTemplate(string source, string name)
        {
            if (source.IndexOf(name, StringComparison.Ordinal) < 0) return false;
            var tokens = SourceTokens.Matches(source).Cast<Match>()
                .Where(match => match.Groups["token"].Success)
                .Select(match => match.Value)
                .ToArray();
            int scope = 0;
            for (int i = 0; i < tokens.Length; i++)
            {
                string token = tokens[i];
                if (token == "{") scope++;
                if (token == "}") scope--;
                if (scope != 0) continue;
                if (token == "namespace")
                {
                    while (i + 1 < tokens.Length && tokens[i + 1] != "{" && tokens[i + 1] != ";") i++;
                    if (i + 1 < tokens.Length && tokens[i + 1] == ";") return false;
                }

                if (token == "class" && i + 2 < tokens.Length &&
                    tokens[i + 1].TrimStart('@') == name && tokens[i + 2] != "<")
                    return true;
            }
            return false;
        }

        private static string FindTemplate(string name, string project)
        {
            var options = new EnumerationOptions
            {
                IgnoreInaccessible = true,
                AttributesToSkip = FileAttributes.Hidden | FileAttributes.System,
            };

            // Bound link traversal even when a junction leads back to an ancestor.
            string Search(DirectoryInfo folder, int links)
            {
                foreach (var file in folder.EnumerateFiles("*.cs", options))
                    if (!file.Name.StartsWith(".", StringComparison.Ordinal) && DeclaresTemplate(File.ReadAllText(file.FullName), name))
                        return Path.GetRelativePath(project, file.FullName).Replace('\\', '/');

                foreach (var child in folder.EnumerateDirectories("*", options))
                {
                    if (child.Name.StartsWith(".", StringComparison.Ordinal) || child.Name.EndsWith("~", StringComparison.Ordinal))
                        continue;
                    int traversed = links + ((child.Attributes & FileAttributes.ReparsePoint) != 0 ? 1 : 0);
                    if (traversed > 8) continue;
                    string existing = Search(child, traversed);
                    if (existing != null) return existing;
                }
                return null;
            }

            return Search(new DirectoryInfo(Application.dataPath), 0);
        }

        private const string SceneExample = @"return SceneProgram.Run(""Assets/Rink.prefab"", level =>
{
    var lights = level.Put(""Lights"");
    var lamp = level.Put(""Lamp"", Vector3.up * 3, parent: lights);
    var light = level.Need<Light>(lamp);
    light.type = LightType.Point;
    light.intensity = 4;
}, placeMissing: true);";

        private const string TuneExample = @"Tune.Refresh();
return Tune.F(""speed"");";
    }
}
