using System;
using System.IO;
using System.Linq;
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

            string destination = Directory.GetParent(Application.dataPath).FullName;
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

            Directory.CreateDirectory(destination);
            bool copied = false;
            string status;
            try
            {
                File.Copy(source, target, overwrite: false);
                copied = true;
                status = $"Copied {assetPath}.";
            }
            catch (IOException) when (File.Exists(target))
            {
                bool matches = File.ReadAllBytes(source).SequenceEqual(File.ReadAllBytes(target));
                status = $"{assetPath} already exists and {(matches ? "matches" : "differs from")} the template.";
            }

            if (copied) AssetDatabase.ImportAsset(assetPath, ImportAssetOptions.ForceSynchronousImport);

            string example = name == "SceneProgram" ? SceneExample : TuneExample;
            return $"{status} Use execute_code with refresh=true once, then run this example:\n{example}";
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
