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
    readonly Dictionary<string, (Mesh draft, Mesh asset)> meshes = new();
    readonly Dictionary<string, GameObject> requested = new();
    readonly HashSet<Component> needed = new();
    readonly Dictionary<Type, Type[]> companions = new();
    Dictionary<string, GameObject> nodes;
    GameObject root;
    readonly List<GameObject> instances = new();
    readonly Dictionary<string, HashSet<string>> edits = new();
    readonly HashSet<Object> targets = new();
    readonly List<string> notes = new();
    string uncertain;
    string origin;
    readonly Dictionary<string, string> meshStamps = new();
    readonly bool overwrite;

    string Stamp => "SceneProgram:" + FileHash(path);
    // Git may check the same file out with other line endings. That is not a hand edit.
    static Hash128 FileHash(string file) => Hash128.Compute(Array.FindAll(File.ReadAllBytes(file), value => value != '\r'));
    static IEnumerable<Scene> Scenes => Enumerable.Range(0, SceneManager.sceneCount)
        .Select(SceneManager.GetSceneAt).Where(scene => scene.isLoaded);

    SceneProgram(string path, bool overwrite) {
        if (EditorApplication.isPlayingOrWillChangePlaymode) throw new InvalidOperationException("Edit mode only");
        var stage = PrefabStageUtility.GetCurrentPrefabStage();
        if (stage != null && stage.scene.isDirty && string.Equals(stage.assetPath, path, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Save or discard unsaved changes in Prefab Mode before updating " + path + ".");
        this.path = path;
        this.overwrite = overwrite;
        origin = "@" + Hash128.Compute(path);
        if (!File.Exists(path)) {
            var moved = FindAssets("t:Prefab", new[] { "Assets" }).Select(GUIDToAssetPath)
                .FirstOrDefault(file => AssetImporter.GetAtPath(file)?.userData.Contains(origin) == true);
            if (moved != null) throw new InvalidOperationException("Prefab moved. Use " + moved);
            return;
        }
        var data = AssetImporter.GetAtPath(path).userData.Split(' ');
        if (data[0] != "" && !data[0].StartsWith("SceneProgram:")) throw new IOException("Importer data in use: " + path);
        if (!overwrite && data[0] != Stamp) throw new InvalidOperationException("Untracked or edited prefab: " + path);
        foreach (var entry in data.Skip(1)) {
            if (entry.StartsWith("@")) { origin = entry; continue; }
            var fields = entry.Split(':');
            if (!File.Exists(GUIDToAssetPath(fields[0]))) { notes.Add("Missing mesh " + fields[0]); continue; }
            meshStamps.Add(fields[0], fields.Length == 2 ? fields[1] : "");
        }
        var asset = LoadAssetAtPath<GameObject>(path);
        foreach (var scene in Scenes)
        foreach (var top in scene.GetRootGameObjects())
        foreach (var child in top.GetComponentsInChildren<Transform>(true)) {
            var node = child.gameObject;
            if (!IsAnyPrefabInstanceRoot(node) || GetCorrespondingObjectFromSourceAtPath(node, path) != asset) continue;
            instances.Add(node);
            if (GetCorrespondingObjectFromSource(node) != asset || GetOutermostPrefabInstanceRoot(node) != node)
                uncertain = "inherited overrides in " + node.name + " (wrapper or variant)";
        }
    }

    void Remember() {
        var importer = AssetImporter.GetAtPath(path);
        var data = string.Join(" ", meshStamps.Select(pair => pair.Key + ":" + pair.Value)
            .Prepend(origin).Prepend(Stamp));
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
        else if (GetCorrespondingObjectFromSource(node) != source) {
            notes.Add("Kept " + name + ": source changed. Use a new name for the new source.");
            requested.Add(name, node);
            Protect(name, "source mismatch");
            return node;
        }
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
        var parts = node.GetComponents<Component>();
        var component = node.TryGetComponent<T>(out var existing) ? existing : node.AddComponent<T>();
        if (!existing) needed.UnionWith(node.GetComponents<Component>().Except(parts));
        needed.Add(component);
        return component;
    }

    Type[] Companions(Type type) {
        if (companions.TryGetValue(type, out var added)) return added;
        return companions[type] = WithDefaultComponent(type, (probe, owner) => probe.GetComponents<Component>()
            .Where(part => part && part != owner && part is not Transform).Select(part => part.GetType()).ToArray());
    }

    bool Required(Component part, IEnumerable<Component> owners, bool includeCompanions = false) => owners
        .Where(owner => owner && owner != part && owner is not Transform)
        .Any(owner => Attribute.GetCustomAttributes(owner.GetType(), typeof(RequireComponent)).Cast<RequireComponent>()
            .Any(dependency => new[] { dependency.m_Type0, dependency.m_Type1, dependency.m_Type2 }
                .Any(type => type != null && type.IsInstanceOfType(part)))
            || (includeCompanions && owner is not MonoBehaviour && Companions(owner.GetType()).Contains(part.GetType())));

    public Mesh Mesh(string name, Mesh draft) {
        if (name != Path.GetFileName(name) || EditorUtility.IsPersistent(draft)) throw new ArgumentException(name);
        string file = Path.ChangeExtension(path, name + ".asset");
        var asset = LoadAssetAtPath<Mesh>(file);
        if (File.Exists(file) && (!asset || !meshStamps.ContainsKey(AssetPathToGUID(file)))) throw new IOException("Unowned mesh: " + file);
        draft.name = Path.GetFileNameWithoutExtension(file);
        meshes.Add(file, (draft, asset));
        return draft;
    }

    void Protect(string name, string reason) {
        if (!edits.TryGetValue(name, out var reasons)) edits.Add(name, reasons = new HashSet<string>());
        reasons.Add(reason);
    }

    // The entire nested instance belongs to the one Put that placed it.
    void Protect(Object target, string reason) {
        if (!target) { uncertain = "unresolved override"; return; }
        var node = target is Component part ? part.gameObject : target as GameObject;
        if (!node || GetAssetPath(node) != path) { uncertain = "unresolved source for " + target.name; return; }
        var owner = GetOutermostPrefabInstanceRoot(node);
        if (owner) {
            reason = node.name + "." + reason;
            node = owner;
            target = GetPrefabInstanceHandle(owner);
        }
        Protect(node.name, reason);
        targets.Add(target);
    }

    // The RectTransform inspector uses this tracker mask to disable individual controls.
    static readonly System.Reflection.PropertyInfo drivenProperties = typeof(RectTransform).GetProperty(
        "drivenProperties", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public |
        System.Reflection.BindingFlags.NonPublic);

    static bool IsDrivenRectTransformOverride(RectTransform rect, string path) {
        if (!rect.drivenByObject || drivenProperties?.GetValue(rect) is not DrivenTransformProperties driven) return false;
        var required = path switch {
            "m_AnchoredPosition" => DrivenTransformProperties.AnchoredPosition,
            "m_LocalPosition" => DrivenTransformProperties.AnchoredPosition3D,
            "m_AnchoredPosition.x" or "m_LocalPosition.x" => DrivenTransformProperties.AnchoredPositionX,
            "m_AnchoredPosition.y" or "m_LocalPosition.y" => DrivenTransformProperties.AnchoredPositionY,
            "m_LocalPosition.z" => DrivenTransformProperties.AnchoredPositionZ,
            "m_LocalRotation" or "m_LocalRotation.x" or "m_LocalRotation.y" or "m_LocalRotation.z" or "m_LocalRotation.w"
                => DrivenTransformProperties.Rotation,
            "m_LocalScale" => DrivenTransformProperties.Scale,
            "m_LocalScale.x" => DrivenTransformProperties.ScaleX,
            "m_LocalScale.y" => DrivenTransformProperties.ScaleY,
            "m_LocalScale.z" => DrivenTransformProperties.ScaleZ,
            "m_AnchorMin" => DrivenTransformProperties.AnchorMin,
            "m_AnchorMin.x" => DrivenTransformProperties.AnchorMinX,
            "m_AnchorMin.y" => DrivenTransformProperties.AnchorMinY,
            "m_AnchorMax" => DrivenTransformProperties.AnchorMax,
            "m_AnchorMax.x" => DrivenTransformProperties.AnchorMaxX,
            "m_AnchorMax.y" => DrivenTransformProperties.AnchorMaxY,
            "m_SizeDelta" => DrivenTransformProperties.SizeDelta,
            "m_SizeDelta.x" => DrivenTransformProperties.SizeDeltaX,
            "m_SizeDelta.y" => DrivenTransformProperties.SizeDeltaY,
            "m_Pivot" => DrivenTransformProperties.Pivot,
            "m_Pivot.x" => DrivenTransformProperties.PivotX,
            "m_Pivot.y" => DrivenTransformProperties.PivotY,
            _ => DrivenTransformProperties.None,
        };
        return required != DrivenTransformProperties.None && (driven & required) == required;
    }

    void Inspect(bool retiring) {
        if (!File.Exists(path)) return;
        if (retiring || instances.Count == 0) {
            var open = Scenes.Select(scene => scene.path).ToHashSet();
            var consumer = FindAssets(retiring ? "" : "t:Scene", new[] { "Assets" }).Select(GUIDToAssetPath)
                .FirstOrDefault(file => file != path && !open.Contains(file) && !IsValidFolder(file)
                    && GetDependencies(file).Contains(path));
            if (consumer != null) uncertain = consumer.EndsWith(".unity", StringComparison.OrdinalIgnoreCase)
                ? "open " + consumer + " to inspect its edits" : "cannot verify edits in " + consumer;
            else if (instances.Count == 0) uncertain = "open the scene containing " + path;
        }
        foreach (var instance in instances) {
            if (GetOutermostPrefabInstanceRoot(instance) != instance || !HasPrefabInstanceAnyOverrides(instance, false)) continue;
            ILookup<RectTransform, RectTransform> rects = null;
            foreach (var edit in GetPropertyModifications(instance)) {
                if (IsDefaultOverride(edit)) continue;
                if (!edit.target) { uncertain = "missing override target"; continue; }
                if (edit.target is RectTransform source) {
                    // Modification targets are prefab assets. Only the live instance has the current driver.
                    rects ??= instance.GetComponentsInChildren<RectTransform>(true)
                        .ToLookup(rect => GetCorrespondingObjectFromSourceAtPath(rect, path));
                    var matches = rects[source];
                    if (matches.Count() == 1 && IsDrivenRectTransformOverride(matches.First(), edit.propertyPath)) continue;
                }
                var field = edit.propertyPath.Split('.')[0].Replace("m_", "");
                Protect(edit.target, edit.target is Transform ? field.Replace("Local", "").ToLowerInvariant()
                    : edit.target.GetType().Name + "." + char.ToLowerInvariant(field[0]) + field.Substring(1));
                Reference(edit.objectReference);
            }
            foreach (var child in GetAddedGameObjects(instance))
                Protect(GetCorrespondingObjectFromSource(child.instanceGameObject.transform.parent.gameObject), "+child");
            foreach (var added in GetAddedComponents(instance)) {
                var part = added.instanceComponent;
                var type = part.GetType();
                var source = GetCorrespondingObjectFromSource(part.gameObject);
                if (type.GetInterface("UnityEngine.Rendering.IAdditionalData") == null) Protect(source, "+" + type.Name);
                else foreach (var field in ChangedCompanionFields(part)) Protect(source, type.Name + "." + field);
            }
            foreach (var part in GetRemovedComponents(instance)) Protect(part.assetComponent, "-component");
#if UNITY_2022_2_OR_NEWER
            foreach (var child in GetRemovedGameObjects(instance)) Protect(child.assetGameObject, "deleted");
#endif
        }
        if (retiring && uncertain == null) References();
        if (uncertain != null) notes.Add((instances.Count == 0 ? "Warning: instance absent, " : "No retirement: ") + uncertain);
    }

    static T WithDefaultComponent<T>(Type type, Func<GameObject, Component, T> inspect) {
        var preview = EditorSceneManager.NewPreviewScene();
        try {
            var node = new GameObject();
            SceneManager.MoveGameObjectToScene(node, preview);
            node.SetActive(false);
            return inspect(node, node.AddComponent(type));
        } finally { EditorSceneManager.ClosePreviewScene(preview); }
    }

    static List<string> ChangedCompanionFields(Component part) =>
        WithDefaultComponent(part.GetType(), (_, baseline) => {
            var fields = new List<string>();
            using var actual = new SerializedObject(part);
            using var defaults = new SerializedObject(baseline);
            using var field = actual.GetIterator();
            for (bool enter = true; field.Next(enter); enter = false) {
                if (field.name is "m_ObjectHideFlags" or "m_CorrespondingSourceObject" or "m_PrefabInstance" or
                    "m_PrefabAsset" or "m_GameObject" or "m_Script" or "m_Version") continue;
                using var value = defaults.FindProperty(field.propertyPath);
                if (value == null || !SerializedProperty.DataEquals(field, value))
                    fields.Add(field.name.StartsWith("m_") ? field.name.Substring(2) : field.name);
            }
            return fields;
        });

    void Reference(Object target) {
        if (!(target is Component || target is GameObject) || !target) return;
        var source = GetAssetPath(target) == path ? target : GetCorrespondingObjectFromSourceAtPath(target, path);
        if (source) Protect(source, "referenced");
    }

    // Program-owned links are not hand edits. Their override values were inspected above.
    void References() {
        var active = SceneManager.GetActiveScene();
        try {
            foreach (var scene in Scenes.ToArray()) {
                if (scene != SceneManager.GetActiveScene() && !SceneManager.SetActiveScene(scene))
                    throw new InvalidOperationException("Cannot inspect lighting settings in " + scene.name + ".");
                var parts = scene.GetRootGameObjects().SelectMany(top => top.GetComponentsInChildren<Component>(true));
                // RenderSettings.sun links to a scene light, and only the active scene exposes its settings.
                foreach (var obj in parts.Append(Unsupported.GetRenderSettings())) {
                    if (!obj) { uncertain = "missing script in " + scene.name; return; }
                    if (obj is Transform) continue;
                    bool generated = obj is Component && GetCorrespondingObjectFromSourceAtPath(obj, path);
                    using var serialized = new SerializedObject(obj);
                    foreach (var field in Links(serialized))
                        if (!generated || field.prefabOverride) Reference(field.objectReferenceValue);
                }
            }
        } finally { SceneManager.SetActiveScene(active); }
    }

    // An asset that was deleted and made again at the same path has the same ID, so nothing differs to save.
    // The loaded prefab and its instances still point at the deleted one until the prefab is imported again.
    void Reconnect() {
        HashSet<Object> Assets(GameObject from) => EditorUtility.CollectDependencies(new Object[] { from })
            .Where(item => item && GetAssetPath(item).StartsWith("Assets/") && GetAssetPath(item) != path).ToHashSet();
        var lost = Assets(root);
        lost.ExceptWith(Assets(LoadAssetAtPath<GameObject>(path)));
        if (lost.Count == 0) return;
        ImportAsset(path, ImportAssetOptions.ForceUpdate);
        notes.Add("Reconnected to remade assets: " + string.Join(", ", lost.Select(item => item.name).Take(8)));
    }

    IEnumerable<SerializedProperty> Links(SerializedObject serialized) {
        using var field = serialized.GetIterator();
        var visited = new HashSet<long>();
        bool descend = true;
        while (field.Next(descend)) {
            descend = true;
            if (field.propertyType == SerializedPropertyType.ObjectReference && field.propertyPath != "m_GameObject")
                yield return field;
            if (field.propertyType != SerializedPropertyType.ManagedReference) continue;
#if UNITY_2022_2_OR_NEWER
            descend = visited.Add(field.managedReferenceId);
#else
            uncertain = "managed references cannot be verified";
            yield break;
#endif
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
        var removed = nodes.Keys.Except(requested.Keys).ToHashSet();
        var retired = new List<Component>();
        foreach (var node in liveNodes.Append(root)) {
            if (node != root && !objectsBefore.Contains(node) && !declared.Contains(node))
                Protect(node.name, "added without Put");
            var parts = node.GetComponents<Component>();
            if (parts.Any(part => !part)) uncertain = "missing component on " + node.name;
            var unneeded = parts.Where(part => part && part is not Transform && !needed.Contains(part)).ToHashSet();
            while (unneeded.RemoveWhere(part => Required(part, parts.Where(owner => !unneeded.Contains(owner)), includeCompanions: true)) > 0) { }
            foreach (var part in unneeded) {
                if (!partsBefore.Contains(part) && (!IsPartOfPrefabInstance(part) || IsAddedComponentOverride(part))) {
                    Protect(node.name, part.GetType().Name + " added without Need");
                    if (node.GetComponents(part.GetType()).Any(partsBefore.Contains) && !Required(part, parts)) Object.DestroyImmediate(part);
                } else if (declared.Contains(node) && !IsPartOfPrefabInstance(node)) retired.Add(part);
            }
        }
        BindMeshes();
        Inspect(removed.Count + retired.Count > 0);
        bool Protected(string name) => uncertain != null || edits.ContainsKey(name);
        var kept = new List<string>();
        string Label(Component part) => part.name + "/" + part.GetType().Name;
        kept.AddRange(retired.Where(part => Protected(part.name)).Select(Label));
        var candidates = retired.Where(part => !Protected(part.name)).ToDictionary(part => part, Label);
        int remaining;
        do {
            remaining = candidates.Keys.Count(part => part);
            foreach (var part in candidates.Keys.Where(part => part && !Required(part, part.GetComponents<Component>())))
                Object.DestroyImmediate(part);
        } while (candidates.Keys.Count(part => part) < remaining);
        var dropped = candidates.Where(pair => !pair.Key).Select(pair => pair.Value).ToList();
        foreach (var node in liveNodes.Where(node => Protected(node.name)))
            for (var parent = node.transform; parent && parent != root.transform; parent = parent.parent)
                if (removed.Remove(parent.name)) kept.Add(parent.name);
        foreach (var name in removed) if (nodes[name]) Object.DestroyImmediate(nodes[name]);
        removed.RemoveWhere(name => nodes[name]);
        var made = requested.Keys.Except(nodes.Keys).ToList();
        var changed = requested.Keys.Intersect(nodes.Keys).Where(name => before[name] != State(nodes[name])).ToList();
        Save(made.Count + changed.Count + removed.Count > 0 || liveNodes.Any(node => node && !objectsBefore.Contains(node))
            || !File.Exists(path), changed);
        Reconnect();
        if (place) {
            var placed = (GameObject)InstantiatePrefab(LoadAssetAtPath<GameObject>(path));
            Undo.RegisterCreatedObjectUndo(placed, "Place level");
            EditorSceneManager.MarkSceneDirty(placed.scene);
        }
        dropped.AddRange(removed);
        if (kept.Count > 0) notes.Add("No longer in the program, kept because " +
            (uncertain == null ? "of hand edits or references" : "the scene could not be fully checked") + ": " + string.Join(", ", kept));
        notes.AddRange(edits.Select(pair => pair.Key + ": " + string.Join(", ", pair.Value)));
        return $"Made {made.Count} {string.Join(", ", made.Take(8))}\nChanged {changed.Count} {string.Join(", ", changed.Take(8))}" +
            $"\nRemoved {dropped.Count} {string.Join(", ", dropped)}" + string.Concat(notes.Select(line => "\n" + line));
    }

    // The builder only sees drafts. Rebind before comparing, so equal meshes retain their IDs without a save.
    void BindMeshes() {
        var assets = meshes.Values.Where(pair => pair.asset).ToDictionary(pair => pair.draft, pair => pair.asset);
        if (assets.Count == 0) return;
        foreach (var part in root.GetComponentsInChildren<Component>(true)) {
            if (part is MeshFilter filter) {
                if (filter.sharedMesh && assets.TryGetValue(filter.sharedMesh, out var asset)) filter.sharedMesh = asset;
                continue;
            }
            if (!part || part is Transform || part is MeshRenderer) continue;
            using var serialized = new SerializedObject(part);
            foreach (var field in Links(serialized))
                if (field.objectReferenceValue is Mesh mesh &&
                    assets.TryGetValue(mesh, out var stored)) field.objectReferenceValue = stored;
            serialized.ApplyModifiedPropertiesWithoutUndo();
        }
    }

    void Save(bool savePrefab, List<string> changed) {
        var writes = meshes.Where(pair => !pair.Value.asset ||
            EditorJsonUtility.ToJson(pair.Value.asset) != EditorJsonUtility.ToJson(pair.Value.draft)).ToArray();
        foreach (var (file, mesh) in writes) if (mesh.asset) CheckMesh(file);
        if (!savePrefab && writes.Length == 0) { Remember(); return; }
        Commit(writes.Select(pair => pair.Key), () => {
            foreach (var (file, mesh) in writes) {
                if (!mesh.asset) {
                    CreateAsset(mesh.draft, file);
                    SaveAssetIfDirty(mesh.draft);
                } else {
                    ReplaceMesh(mesh.asset, mesh.draft);
                    EditorUtility.SetDirty(mesh.asset);
                    SaveAssetIfDirty(mesh.asset);
                }
                changed.Add(Path.GetFileName(file));
            }
            if (savePrefab && !SaveAsPrefabAsset(root, path)) throw new IOException(path);
        });
    }

    // Unity can flag freshly created skinned meshes dirty. Compare actual live and saved content.
    static string Digest(string file) => FileHash(file) + "/" +
        Hash128.Compute(EditorJsonUtility.ToJson(LoadAssetAtPath<Mesh>(file)));

    void CheckMesh(string file) {
        if (!overwrite && (!meshStamps.TryGetValue(AssetPathToGUID(file), out var saved) || saved != Digest(file)))
            throw new InvalidOperationException("Unverified or edited mesh: " + file);
    }

    // History covers normal Restore. This preimage also covers a failed first save and a partially written archive.
    void Commit(IEnumerable<string> files, Action write) {
        var existing = File.Exists(path);
        var assets = files.Append(path).Distinct().ToArray();
        var before = assets.SelectMany(file => new[] { file, file + ".meta" }).Append(Archive)
            .ToDictionary(file => file, file => File.Exists(file) ? File.ReadAllBytes(file) : null);
        try {
            if (existing) History();
            write();
            foreach (var file in assets.Where(file => file != path)) meshStamps[AssetPathToGUID(file)] = Digest(file);
            Remember();
        } catch {
            foreach (var file in assets)
                if (before[file] == null && before[file + ".meta"] == null && File.Exists(file)) DeleteAsset(file);
            foreach (var (file, data) in before) {
                if (data != null) File.WriteAllBytes(file, data);
                else if (File.Exists(file)) File.Delete(file);
            }
            foreach (var file in assets.Where(File.Exists)) ImportAsset(file, ImportAssetOptions.ForceUpdate);
            throw;
        }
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
            return level.Build(build, !asset || (level.instances.Count == 0 && placeMissing));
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
        foreach (var guid in meshStamps.Keys.Prepend(AssetPathToGUID(path)))
            archive.CreateEntryFromFile(GUIDToAssetPath(guid), version + guid, System.IO.Compression.CompressionLevel.Fastest);
        foreach (var entry in Versions(archive).Skip(5).SelectMany(group => group)) entry.Delete();
    }

    public static void Restore(string path, int versionsBack = 1, bool overwrite = false) {
        var level = new SceneProgram(path, overwrite);
        level.Inspect(true);
        if (level.uncertain != null) throw new InvalidOperationException("Cannot restore: " + level.uncertain);
        var files = new Dictionary<string, byte[]>();
        using (var archive = ZipFile.OpenRead(level.Archive))
            foreach (var entry in Versions(archive).ElementAt(versionsBack - 1)) {
                if (entry.Name != AssetPathToGUID(path) && !level.meshStamps.ContainsKey(entry.Name)) throw new IOException("Unowned backup");
                using var reader = new BinaryReader(entry.Open());
                files.Add(GUIDToAssetPath(entry.Name), reader.ReadBytes((int)entry.Length));
            }
        var yaml = System.Text.Encoding.UTF8.GetString(files[path]).Replace("\r", "");
        foreach (var target in level.targets)
            if (!target || !TryGetGUIDAndLocalFileIdentifier(target, out string guid, out long id) ||
                guid != AssetPathToGUID(path) || !yaml.Contains("&" + id + "\n"))
                throw new InvalidOperationException("Restore would lose edits: " + (target ? target.name : path));
        var changes = files.Keys.Where(file => !File.ReadAllBytes(file).SequenceEqual(files[file])).OrderBy(file => file == path).ToArray();
        foreach (var file in changes.Where(file => file != path)) level.CheckMesh(file);
        if (changes.Length == 0) return;
        level.Commit(changes, () => {
            foreach (var file in changes) {
                File.WriteAllBytes(file, files[file]);
                ImportAsset(file, ImportAssetOptions.ForceUpdate);
            }
        });
    }
}
