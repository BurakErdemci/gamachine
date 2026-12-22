using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEngine.Rendering;
using static UnityEditor.AssetDatabase;
using static UnityEditor.PrefabUtility;
using Object = UnityEngine.Object;

public sealed class SceneProgram {
    readonly string path;
    readonly List<string> meshIds = new();
    readonly Dictionary<string, (Mesh draft, Mesh asset)> meshes = new();
    readonly Dictionary<string, GameObject> requested = new();
    readonly HashSet<Component> needed = new();
    Dictionary<string, GameObject> nodes;
    GameObject root, instance;


    string Stamp => "SceneProgram:" + Hash128.Compute(File.ReadAllBytes(path));

    SceneProgram(string path, bool overwrite) {
        if (EditorApplication.isPlayingOrWillChangePlaymode) throw new InvalidOperationException("Edit mode only");
        this.path = path;
        if (!File.Exists(path)) return;
        var asset = LoadAssetAtPath<GameObject>(path);
        instance = SceneManager.GetActiveScene().GetRootGameObjects()
            .SelectMany(node => node.GetComponentsInChildren<Transform>(true)).Select(child => child.gameObject)
            .SingleOrDefault(node => GetCorrespondingObjectFromSource(node) == asset);
        var data = AssetImporter.GetAtPath(path).userData.Split(' ');
        if (data[0] != "" && !data[0].StartsWith("SceneProgram:")) throw new IOException("Importer data in use: " + path);
        if (!overwrite && data[0] != Stamp) throw new InvalidOperationException("Untracked or edited prefab: " + path);
        meshIds.AddRange(data.Skip(1));
    }

    void Remember() {
        var importer = AssetImporter.GetAtPath(path);
        var data = string.Join(" ", meshIds.Prepend(Stamp));
        if (data == importer.userData) return;
        importer.userData = data;
        importer.SaveAndReimport();
    }

    public GameObject Put(string name, Vector3 position = default, Quaternion? rotation = null,
        Vector3? scale = null, GameObject source = null, GameObject parent = null) {
        var parts = name.Split('/');
        if (parts.Length == 2 && !requested.TryGetValue(parts[0], out parent)) parent = Put(parts[0]);
        if (parts.Length > 2 || string.IsNullOrWhiteSpace(parts.Last())) throw new ArgumentException("Invalid name: " + name);
        name = parts.Last();
        if (requested.ContainsKey(name)) throw new ArgumentException("Duplicate name: " + name);
        if (parent && requested.GetValueOrDefault(parent.name) != parent) throw new ArgumentException("Declare parent first: " + parent.name);
        if (!nodes.TryGetValue(name, out var node))
            node = source ? (GameObject)InstantiatePrefab(source, root.scene) : new GameObject(name);
        requested.Add(name, node);
        node.name = name;
        var transform = node.transform;
        var targetParent = parent ? parent.transform : root.transform;
        if (transform.parent != targetParent) transform.SetParent(targetParent, false);
        transform.localPosition = position;
        transform.localRotation = rotation ?? Quaternion.identity;
        transform.localScale = scale ?? Vector3.one;
        if (source) RecordPrefabInstancePropertyModifications(transform);
        return node;
    }

    public T Need<T>(GameObject node) where T : Component {
        var component = node.TryGetComponent<T>(out var existing) ? existing : node.AddComponent<T>();
        needed.Add(component);
        return component;
    }

    public Mesh Mesh(string name, Mesh draft) {
        if (name != Path.GetFileName(name) || EditorUtility.IsPersistent(draft)) throw new ArgumentException(name);
        string file = Path.ChangeExtension(path, name + ".asset");
        var asset = LoadAssetAtPath<Mesh>(file);
        if (File.Exists(file) && (!asset || !meshIds.Contains(AssetPathToGUID(file)))) throw new IOException("Unowned mesh: " + file);
        draft.name = Path.GetFileNameWithoutExtension(file);
        meshes.Add(file, (draft, asset));
        return asset ? asset : draft;
    }

    IEnumerable<(Object target, string field)> Edits(bool references) {
        if (!instance) yield break;
        if (references) foreach (var target in References()) yield return (target, "referenced");
        if (!HasPrefabInstanceAnyOverrides(instance, false)) yield break;
        Object Source(GameObject node) => GetCorrespondingObjectFromSource(node);
        foreach (var edit in GetPropertyModifications(instance).Where(edit => edit.target && !IsDefaultOverride(edit))) {
            var field = edit.propertyPath.Split('.')[0].Replace("m_", "");
            yield return (edit.target, edit.target is Transform ? field.Replace("Local", "").ToLowerInvariant()
                : edit.target.GetType().Name + "." + char.ToLowerInvariant(field[0]) + field.Substring(1));
        }
        foreach (var child in GetAddedGameObjects(instance)) yield return (Source(child.instanceGameObject.transform.parent.gameObject), "+child");
        foreach (var added in GetAddedComponents(instance)) {
            var part = added.instanceComponent;
            var type = part.GetType();
            var source = Source(part.gameObject);
            if (type.GetInterface("UnityEngine.Rendering.IAdditionalData") == null) {
                yield return (source, "+" + type.Name);
                continue;
            }
            foreach (var field in ChangedCompanionFields(part)) yield return (source, type.Name + "." + field);
        }
        foreach (var part in GetRemovedComponents(instance)) yield return (part.assetComponent, "-" + part.assetComponent.GetType().Name);
#if UNITY_2022_2_OR_NEWER
        foreach (var child in GetRemovedGameObjects(instance)) yield return (child.assetGameObject, "deleted");
#endif
    }

    static List<string> ChangedCompanionFields(Component part) {
        // Added overrides have no prefab source to compare against.
        var fields = new List<string>();
        var preview = EditorSceneManager.NewPreviewScene();
        try {
            var node = new GameObject();
            SceneManager.MoveGameObjectToScene(node, preview);
            node.SetActive(false);
            var baseline = node.AddComponent(part.GetType());
            using var actual = new SerializedObject(part);
            using var defaults = new SerializedObject(baseline);
            using var field = actual.GetIterator();
            for (bool enter = true; field.Next(enter); enter = false) {
                switch (field.name) {
                    case "m_ObjectHideFlags":
                    case "m_CorrespondingSourceObject":
                    case "m_PrefabInstance":
                    case "m_PrefabAsset":
                    case "m_GameObject":
                    case "m_Script":
                    case "m_Version":
                        continue;
                }
                using var value = defaults.FindProperty(field.propertyPath);
                if (value == null || !SerializedProperty.DataEquals(field, value))
                    fields.Add(field.name.StartsWith("m_") ? field.name.Substring(2) : field.name);
            }
        } finally {
            EditorSceneManager.ClosePreviewScene(preview);
        }
        return fields;
    }

    IEnumerable<Object> References() {
        foreach (var owner in instance.scene.GetRootGameObjects().Where(node => node != instance))
        foreach (var part in owner.GetComponentsInChildren<Component>(true).Where(item => item && !(item is Transform))) {
            using var serialized = new SerializedObject(part);
            var field = serialized.GetIterator();
            bool descend = true;
            while (field.Next(descend)) {
                descend = field.propertyType != SerializedPropertyType.ManagedReference;
                if (field.propertyType != SerializedPropertyType.ObjectReference) continue;
                var target = field.objectReferenceValue;
                var node = target is Component link ? link.gameObject : target as GameObject;
                if (node && node.transform.IsChildOf(instance.transform)) yield return GetCorrespondingObjectFromSource(target);
            }
        }
    }

    IEnumerable<GameObject> OwnedNodes() => root.GetComponentsInChildren<Transform>(true).Skip(1)
        .Select(child => child.gameObject)
        .Where(node => !IsPartOfPrefabInstance(node) || IsOutermostPrefabInstanceRoot(node));

    static string State(GameObject node) => node.transform.parent.name + EditorJsonUtility.ToJson(node) +
        string.Join("\n", node.GetComponents<Component>().Select(part => EditorJsonUtility.ToJson(part)));

    string Build(Action<SceneProgram> build, bool place) {
        nodes = OwnedNodes().ToDictionary(node => node.name);
        var before = nodes.ToDictionary(pair => pair.Key, pair => State(pair.Value));
        var objectsBefore = nodes.Values.ToHashSet();
        var partsBefore = root.GetComponentsInChildren<Component>(true).ToHashSet();
        build(this);

        var liveNodes = OwnedNodes().ToArray();
        var declared = requested.Values.ToHashSet();
        var undeclaredNodes = liveNodes.Where(node => !objectsBefore.Contains(node) && !declared.Contains(node)).ToArray();
        var undeclaredParts = liveNodes.Append(root).SelectMany(node => node.GetComponents<Component>())
            .Where(part => part && !(part is Transform) && !partsBefore.Contains(part) && !needed.Contains(part) &&
                (!IsPartOfPrefabInstance(part) || IsAddedComponentOverride(part))).ToArray();
        needed.UnionWith(undeclaredParts);

        var removed = nodes.Keys.Except(requested.Keys).ToHashSet();
        foreach (var node in undeclaredNodes.Concat(undeclaredParts.Select(part => part.gameObject)))
            for (var parent = node.transform; parent != root.transform; parent = parent.parent)
                removed.Remove(parent.name);
        var edits = Edits(removed.Count > 0).Where(edit => edit.target).ToLookup(edit => edit.target.name, edit => edit.field);
        var kept = new List<string>();
        foreach (var group in edits.Where(group => nodes.ContainsKey(group.Key)))
            for (var parent = nodes[group.Key].transform; parent != root.transform; parent = parent.parent)
                if (removed.Remove(parent.name)) kept.Add(parent.name);
        foreach (var name in removed) if (nodes[name]) Object.DestroyImmediate(nodes[name]);
        foreach (var node in requested.Values.Where(node => !IsPartOfPrefabInstance(node)))
            foreach (var part in node.GetComponents<Component>().Reverse())
                if (!(part is Transform) && !needed.Contains(part) &&
                    !edits[node.name].Any(field => field.StartsWith(part.GetType().Name + "."))) Object.DestroyImmediate(part);
        var made = requested.Keys.Except(nodes.Keys).ToList();
        var changed = requested.Keys.Intersect(nodes.Keys).Where(name => before[name] != State(nodes[name])).ToList();
        Save(made.Count + changed.Count + removed.Count + undeclaredNodes.Length + undeclaredParts.Length > 0
            || !File.Exists(path), changed);
        if (place) {
            instance = (GameObject)InstantiatePrefab(LoadAssetAtPath<GameObject>(path));
            Undo.RegisterCreatedObjectUndo(instance, "Place level");
            EditorSceneManager.MarkSceneDirty(instance.scene);
        }
        var report = Report(made, changed, removed, kept, edits);
        if (undeclaredNodes.Length > 0)
            report += "\nKept children added without Put; use Put: " + string.Join(", ", undeclaredNodes.Select(node => node.name));
        if (undeclaredParts.Length > 0)
            report += "\nKept components added without Need; use Need: " +
                string.Join(", ", undeclaredParts.Select(part => part.gameObject.name + "/" + part.GetType().Name));
        return report;
    }

    string Report(List<string> made, List<string> changed, HashSet<string> removed, List<string> kept, ILookup<string, string> edits) {
        string Names(string label, ICollection<string> names) => $"{label} {names.Count} " + string.Join(", ", names.Take(8));
        var lines = new List<string> { Names("Made", made), Names("Changed", changed), Names("Removed", removed) };
        if (kept.Count > 0) lines.Add("No longer in the program, kept because it was changed by hand: " + string.Join(", ", kept));
        if (!instance) lines.Add("Warning: instance absent");
        lines.AddRange(edits.Select(group => group.Key + ": " + string.Join(", ", group.Distinct())));
        return string.Join("\n", lines.Count > 12 ? lines.Take(11).Append($"+{lines.Count - 11} more") : lines);
    }

    void Save(bool savePrefab, List<string> changed) {
        var writes = meshes.Where(pair => !pair.Value.asset ||
            EditorJsonUtility.ToJson(pair.Value.asset) != EditorJsonUtility.ToJson(pair.Value.draft)).ToArray();
        if (!savePrefab && writes.Length == 0) {
            Remember();
            return;
        }
        if (File.Exists(path)) History();
        foreach (var (file, mesh) in writes) {
            if (!mesh.asset) {
                CreateAsset(mesh.draft, file);
                meshIds.Add(AssetPathToGUID(file));
            } else {
                ReplaceMesh(mesh.asset, mesh.draft);
                EditorUtility.SetDirty(mesh.asset);
                SaveAssetIfDirty(mesh.asset);
            }
            changed.Add(Path.GetFileName(file));
        }
        if (savePrefab && !SaveAsPrefabAsset(root, path)) throw new IOException(path);
        Remember();
    }

    static void ReplaceMesh(Mesh asset, Mesh draft) {
        // Reset the live mesh and rebuild its buffers without replacing the referenced asset.
        asset.Clear(false);
        asset.ClearBlendShapes();
        asset.indexFormat = draft.indexFormat;
        using (var snapshot = UnityEngine.Mesh.AcquireReadOnlyMeshData(draft)) {
            var data = snapshot[0];
            const MeshUpdateFlags flags = MeshUpdateFlags.DontRecalculateBounds;
            if (data.vertexCount > 0) {
                asset.SetVertexBufferParams(data.vertexCount, draft.GetVertexAttributes());
                for (int stream = 0; stream < data.vertexBufferCount; stream++) {
                    var vertices = data.GetVertexData<byte>(stream);
                    asset.SetVertexBufferData(vertices, 0, 0, vertices.Length, stream, flags);
                }
            }
            if (draft.indexFormat == IndexFormat.UInt16) {
                var indices = data.GetIndexData<ushort>();
                asset.SetIndexBufferParams(indices.Length, draft.indexFormat);
                asset.SetIndexBufferData(indices, 0, 0, indices.Length, flags);
            } else {
                var indices = data.GetIndexData<uint>();
                asset.SetIndexBufferParams(indices.Length, draft.indexFormat);
                asset.SetIndexBufferData(indices, 0, 0, indices.Length, flags);
            }
            asset.subMeshCount = data.subMeshCount;
            for (int subMesh = 0; subMesh < data.subMeshCount; subMesh++)
                asset.SetSubMesh(subMesh, data.GetSubMesh(subMesh), flags);
        }

        asset.bindposes = draft.bindposes;
        var weights = draft.GetAllBoneWeights();
        if (weights.Length > 0) asset.SetBoneWeights(draft.GetBonesPerVertex(), weights);
        asset.bounds = draft.bounds;
        if (draft.blendShapeCount == 0) return;
        var positions = new Vector3[draft.vertexCount];
        var normals = new Vector3[draft.vertexCount];
        var tangents = new Vector3[draft.vertexCount];
        for (int shape = 0; shape < draft.blendShapeCount; shape++)
            for (int frame = 0; frame < draft.GetBlendShapeFrameCount(shape); frame++) {
                draft.GetBlendShapeFrameVertices(shape, frame, positions, normals, tangents);
                asset.AddBlendShapeFrame(draft.GetBlendShapeName(shape), draft.GetBlendShapeFrameWeight(shape, frame),
                    positions, normals, tangents);
            }
    }

    public static string Run(string path, Action<SceneProgram> build, bool placeMissing = false, bool overwrite = false) {
        var level = new SceneProgram(path, overwrite);
        var asset = LoadAssetAtPath<GameObject>(path);
        level.root = asset ? LoadPrefabContents(path) : new GameObject(Path.GetFileNameWithoutExtension(path));
        if (!asset) SceneManager.MoveGameObjectToScene(level.root, EditorSceneManager.NewPreviewScene());
        try {
            return level.Build(build, !asset || (!level.instance && placeMissing));
        } finally {
            foreach (var mesh in level.meshes.Values)
                if (!EditorUtility.IsPersistent(mesh.draft)) Object.DestroyImmediate(mesh.draft);
            if (asset) UnloadPrefabContents(level.root);
            else EditorSceneManager.ClosePreviewScene(level.root.scene);
        }
    }

    string Archive => "Library/SceneProgram/" + AssetPathToGUID(path) + ".zip";

    static IEnumerable<IGrouping<string, ZipArchiveEntry>> Versions(ZipArchive archive) =>
        archive.Entries.Where(entry => entry.FullName.StartsWith("SP")).GroupBy(entry => entry.FullName.Split('/')[0]).OrderByDescending(group => group.Key);

    void History() {
        Directory.CreateDirectory("Library/SceneProgram");
        using var archive = ZipFile.Open(Archive, ZipArchiveMode.Update);
        var version = "SP" + DateTime.UtcNow.Ticks + "/";
        foreach (var guid in meshIds.Prepend(AssetPathToGUID(path)))
            archive.CreateEntryFromFile(GUIDToAssetPath(guid), version + guid, System.IO.Compression.CompressionLevel.Fastest);
        foreach (var entry in Versions(archive).Skip(5).SelectMany(group => group)) entry.Delete();
    }

    public static void Restore(string path, int versionsBack = 1, bool overwrite = false) {
        var level = new SceneProgram(path, overwrite);
        var files = new Dictionary<string, byte[]>();
        using (var archive = ZipFile.OpenRead(level.Archive))
            foreach (var entry in Versions(archive).ElementAt(versionsBack - 1)) {
                if (entry.Name != AssetPathToGUID(path) && !level.meshIds.Contains(entry.Name)) throw new IOException("Unowned backup");
                using var reader = new BinaryReader(entry.Open());
                files.Add(GUIDToAssetPath(entry.Name), reader.ReadBytes((int)entry.Length));
            }
        // A restore must not strand overrides on IDs absent from the older source.
        var yaml = System.Text.Encoding.UTF8.GetString(files[path]).Replace("\r", "");
        foreach (var target in level.Edits(true).Select(edit => edit.target).Where(item => item).Distinct())
            if (TryGetGUIDAndLocalFileIdentifier(target, out string guid, out long id) && !yaml.Contains("&" + id + "\n"))
                throw new InvalidOperationException("Restore would lose edits: " + target.name);
        level.History();
        foreach (var (file, bytes) in files.OrderBy(pair => pair.Key == path))
            if (!File.ReadAllBytes(file).SequenceEqual(bytes)) {
                File.WriteAllBytes(file, bytes);
                ImportAsset(file, ImportAssetOptions.ForceUpdate);
            }
        level.Remember();
    }
}
