using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using UnityEngine;

public static class Tune
{
    static Dictionary<string, Vector4> all = new();
    static readonly HashSet<string> missing = new();
    static DateTime? stamp;
    static float nextLook;
    static string file;

    public static int Reads { get; private set; }

    public static string File_ => file ??= Path.Combine(Application.streamingAssetsPath, "tune.txt");

    // Android and WebGL do not expose StreamingAssets as a plain file, so those players read zero.
    static bool CanReadFile => Application.platform != RuntimePlatform.Android &&
        Application.platform != RuntimePlatform.WebGLPlayer;

    // Call from Update to pick up changes, or pass true to check immediately in an editor program.
    public static void Refresh(bool now = false)
    {
        if (!CanReadFile) return;
        float time = Time.realtimeSinceStartup;
        if (!now && time < nextLook) return;
        nextLook = time + .25f;

        try
        {
            string path = File_;
            if (!File.Exists(path))
            {
#if UNITY_EDITOR
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using var stream = new FileStream(path, FileMode.CreateNew);
                using var writer = new StreamWriter(stream);
                writer.Write("speed 4\n_tint 0.2 0.6 1 1\n");
#else
                return;
#endif
            }

            var latest = File.GetLastWriteTimeUtc(path);
            if (latest == stamp) return;
            var lines = File.ReadAllLines(path);
            stamp = latest;
            Reads++;
            var values = new Dictionary<string, Vector4>(StringComparer.Ordinal);
            for (int lineNumber = 0; lineNumber < lines.Length; lineNumber++)
            {
                var line = lines[lineNumber];
                int comment = line.IndexOf('#');
                if (comment >= 0) line = line.Substring(0, comment);
                var words = line.Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
                if (words.Length == 0) continue;
                if (words.Length < 2 || words.Length > 5)
                {
                    Debug.LogError($"tune.txt line {lineNumber + 1}: expected a name and one to four numbers.");
                    return;
                }

                var value = Vector4.zero;
                for (int i = 1; i < words.Length; i++)
                {
                    if (!float.TryParse(words[i], NumberStyles.Float, CultureInfo.InvariantCulture, out float number)
                        || float.IsNaN(number) || float.IsInfinity(number))
                    {
                        Debug.LogError($"tune.txt line {lineNumber + 1}: '{words[i]}' is not a finite number.");
                        return;
                    }
                    value[i - 1] = number;
                }
                values[words[0]] = value;
            }

            foreach (var key in all.Keys)
                if (key[0] == '_' && !values.ContainsKey(key)) Shader.SetGlobalVector(key, Vector4.zero);
            all = values;
            missing.Clear();
            Push();
        }
        catch (IOException error)
        {
            Debug.LogWarning($"Could not read tune.txt: {error.Message}");
        }
        catch (UnauthorizedAccessException error)
        {
            Debug.LogWarning($"Could not read tune.txt: {error.Message}");
        }
    }

    // Call again if the scene or a domain reload reset the shader globals.
    public static void Push()
    {
        foreach (var entry in all)
            if (entry.Key[0] == '_') Shader.SetGlobalVector(entry.Key, entry.Value);
    }

    public static float F(string key) => V(key).x;

    public static Vector4 V(string key)
    {
        if (!CanReadFile) return Vector4.zero;
        if (stamp == null) Refresh();
        if (all.TryGetValue(key, out var value)) return value;
        if (missing.Add(key)) Debug.LogError($"tune.txt has no '{key}'.");
        return Vector4.zero;
    }
}
