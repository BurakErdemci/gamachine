using System;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

// Invoke only in a disposable project copy with the package under test.
[InitializeOnLoad]
public static class FixtureBenchmark
{
    private const string Folder = "Assets/FixtureBenchmark";
    private const string Host = Folder + "/Host.unity";
    private const string Key = "FixtureBenchmark.Index";
    private static string PathOf(int i) => $"{Folder}/Test{i}.prefab";

    static FixtureBenchmark() => EditorApplication.update += Poll;

    public static void Run()
    {
        if (!Application.isBatchMode || string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("GAMACHINE_LANE_ID"))
            || Directory.Exists(Folder))
            throw new InvalidOperationException("Requires a fresh disposable lane copy in batch mode.");
        AssetDatabase.CreateFolder("Assets", "FixtureBenchmark");
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        for (int i = 0; i < 6; i++) Build(i);
        if (!EditorSceneManager.SaveScene(scene, Host)) throw new IOException("Failed to create benchmark host.");
        EditorApplication.delayCall += () => Start(0);
    }

    private static void Build(int i)
    {
        var root = new GameObject("Test" + i);
        if (i == 5) root.AddComponent<CounterProbe>();
        else
        {
            var probe = root.AddComponent<LandingProbe>();
            probe.ticks = 80 + 5 * i;
            probe.invert = i == 3;
            var floor = new GameObject("Floor");
            floor.transform.parent = root.transform;
            floor.transform.position = Vector3.down * 0.5f;
            floor.transform.localScale = new Vector3(12, 1, 12);
            var ball = new GameObject("Ball");
            probe.body = ball.transform;
            ball.transform.parent = root.transform;
            ball.transform.position = Vector3.up * 3;
            if (i % 2 == 0)
            {
                floor.AddComponent<BoxCollider>();
                ball.AddComponent<SphereCollider>();
                ball.AddComponent<Rigidbody>();
            }
            else
            {
                floor.AddComponent<BoxCollider2D>();
                ball.AddComponent<CircleCollider2D>();
                ball.AddComponent<Rigidbody2D>();
            }
        }
        PrefabUtility.SaveAsPrefabAsset(root, PathOf(i));
        UnityEngine.Object.DestroyImmediate(root);
    }

    private static void Start(int index)
    {
        int[] ids = index == 0 ? new[] { 0 } : index == 3 ? new[] { 0, 5, 0, 5, 6 } : new[] { 0, 1, 2, 3, 4 };
        var reply = RunPlaytestTool.HandleCommand(new JObject
        {
            ["action"] = "fixtures", ["fixtures"] = new JArray(ids.Select(PathOf)), ["sequential"] = index == 1
        });
        if (reply is ErrorResponse error) { Debug.LogError(error.Error); EditorApplication.Exit(2); return; }
        SessionState.SetInt(Key, index);
    }

    private static void Poll()
    {
        int index = SessionState.GetInt(Key, -1);
        if (index < 0) return;
        var reply = RunPlaytestTool.HandleCommand(new JObject { ["action"] = "status" });
        if (reply is PendingResponse) return;
        SessionState.EraseInt(Key);
        if (!(reply is SuccessResponse ok) || SceneManager.GetActiveScene().path != Host)
        {
            Debug.LogError(JObject.FromObject(reply));
            EditorApplication.Exit(3);
            return;
        }
        File.WriteAllText($"fixture-{index}.json", ok.Data.ToString());
        if (index < 3) EditorApplication.delayCall += () => Start(index + 1);
        else
        {
            var solo = JObject.Parse(File.ReadAllText("fixture-1.json"));
            var group = JObject.Parse(File.ReadAllText("fixture-2.json"));
            var mixed = (JObject)ok.Data;
            int matches = Enumerable.Range(0, 5).Count(i =>
                solo["results"][i].Value<bool>("passed") == (i != 3) &&
                group["results"][i].Value<bool>("passed") == (i != 3) &&
                group["results"][i].Value<string>("message") == "landed" &&
                group["results"][i].Value<string>("mode") == "parallel" &&
                solo["results"][i].Value<string>("mode") == "solo" &&
                solo["results"][i].Value<int>("steps") == group["results"][i].Value<int>("steps"));
            bool fallback = mixed.Value<int>("passed") == 4 &&
                mixed["results"].Select(r => r.Value<string>("mode")).SequenceEqual(
                    new[] { "parallel", "solo", "parallel", "solo", "invalid" });
            Debug.Log($"Fixtures: solo {solo["seconds"]}s, parallel {group["seconds"]}s, matched {matches}/5, fallback {fallback}");
            EditorApplication.Exit(matches == 5 && fallback ? 0 : 4);
        }
    }
}
