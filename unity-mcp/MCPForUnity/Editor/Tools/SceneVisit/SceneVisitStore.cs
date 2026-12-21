using System;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal static class SceneVisitStore
    {
        internal static string Folder => Path.Combine(Path.GetDirectoryName(Application.dataPath), "Library", "Gamachine");
        internal static string StorePath => Path.Combine(Folder, "scene-visits.json");

        internal static JObject Find(string id) =>
            ReadEntries().OfType<JObject>().LastOrDefault(entry => (string)entry["id"] == id);

        internal static void Put(string id, string hash, JObject reply)
        {
            var entries = ReadEntries();
            foreach (var entry in entries.OfType<JObject>().Where(entry => (string)entry["id"] == id).ToArray())
                entry.Remove();

            var stored = (JObject)reply.DeepClone();
            if (stored["data"] is JObject data)
            {
                data.Remove("imageBase64");
                data.Remove("imageWidth");
                data.Remove("imageHeight");
            }

            entries.Add(new JObject { ["id"] = id, ["hash"] = hash, ["reply"] = stored });
            while (entries.Count > 50)
                entries.RemoveAt(0);
            WriteAtomic(StorePath, Encoding.UTF8.GetBytes(entries.ToString(Formatting.None)));
        }

        private static JArray ReadEntries() =>
            File.Exists(StorePath) ? JArray.Parse(File.ReadAllText(StorePath)) : new JArray();

        internal static string HashRequest(JObject request) =>
            Hash(Encoding.UTF8.GetBytes(Canonicalize(request).ToString(Formatting.None)));

        internal static string Hash(byte[] bytes)
        {
            using var sha = SHA256.Create();
            return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
        }

        private static JToken Canonicalize(JToken token) => token switch
        {
            JObject obj => new JObject(obj.Properties().OrderBy(p => p.Name, StringComparer.Ordinal)
                .Select(p => new JProperty(p.Name, Canonicalize(p.Value)))),
            JArray array => new JArray(array.Select(Canonicalize)),
            _ => token.DeepClone()
        };

        private static void ReplaceExisting(string pending, string path)
        {
            // Windows can briefly lock a file that Unity just saved or imported.
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    File.Replace(pending, path, null);
                    return;
                }
                catch (IOException) when (attempt < 2 && File.Exists(pending) && File.Exists(path))
                {
                    System.Threading.Thread.Sleep(25 * (attempt + 1));
                }
                catch (IOException ex)
                {
                    throw new IOException($"Could not replace '{path}': {ex.Message}", ex);
                }
            }
        }

        internal static void WriteAtomic(string path, byte[] bytes)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string pending = path + ".pending";
            try
            {
                File.WriteAllBytes(pending, bytes);
                if (File.Exists(path))
                    ReplaceExisting(pending, path);
                else
                    File.Move(pending, path);
            }
            finally
            {
                if (File.Exists(pending))
                    File.Delete(pending);
            }
        }
    }
}
