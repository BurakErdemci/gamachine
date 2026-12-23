using System;
using System.Reflection;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;

namespace MCPForUnityTests.Editor.Tools
{
    public class MaterialNotAppliedTests
    {
        private string path;
        private readonly string shader = "Standard";

        [SetUp]
        public void SetUp() => path = $"Assets/NotApplied-{Guid.NewGuid():N}.mat";

        [TearDown]
        public void TearDown()
        {
            if (AssetDatabase.LoadMainAssetAtPath(path) != null) AssetDatabase.DeleteAsset(path);
            if (AssetDatabase.LoadMainAssetAtPath(SavedCopyPath) != null) AssetDatabase.DeleteAsset(SavedCopyPath);
        }

        [TestCase(true)]
        [TestCase(false)]
        public void CreateReportsPartialApplication(bool viaMaterialTool)
        {
            var args = new JObject
            {
                ["action"] = "create", ["path"] = path, ["materialPath"] = path, ["assetType"] = "material",
                ["shader"] = shader, ["properties"] = new JObject
                {
                    ["shader"] = shader, ["_Metallic"] = 0.42f, ["_Metalic"] = 0.7f, ["_Glossiness"] = "banana",
                },
            };
            var result = Reply(viaMaterialTool ? ManageMaterial.HandleCommand(args) : ManageAsset.HandleCommand(args));
            IsPartial(result);
            Assert.That(AssetDatabase.LoadAssetAtPath<Material>(path).GetFloat("_Metallic"), Is.EqualTo(0.42f));
        }

        [Test]
        public void ModifyReportsPartialApplicationAndAllRejected()
        {
            Create();
            var args = new JObject
            {
                ["action"] = "modify", ["path"] = path, ["properties"] = new JObject
                {
                    ["_Metallic"] = 0.42f, ["_Metalic"] = 0.7f, ["_Glossiness"] = "banana",
                },
            };
            IsPartial(Reply(ManageAsset.HandleCommand(args)));
            Assert.That(AssetDatabase.LoadAssetAtPath<Material>(path).GetFloat("_Metallic"), Is.EqualTo(0.42f));
            ((JObject)args["properties"]).Remove("_Metallic");
            var result = Reply(ManageAsset.HandleCommand(args));
            Assert.That(result.Value<bool>("success"), Is.False, result.ToString());
            HasRejections(result);
        }

        [Test]
        public void SinglePropertyDistinguishesMissingPropertyAndBadValue()
        {
            Create();
            var args = new JObject
            {
                ["action"] = "set_material_shader_property", ["materialPath"] = path,
                ["property"] = "_Metalic", ["value"] = "banana",
            };
            var missing = Reply(ManageMaterial.HandleCommand(args));
            args["property"] = "_Metallic";
            var bad = Reply(ManageMaterial.HandleCommand(args));
            Assert.That(missing.Value<bool>("success"), Is.False);
            Assert.That(missing.Value<string>("error"), Does.Contain("no property").And.Contain("_Metalic").And.Contain("_Metallic"));
            Assert.That(bad.Value<bool>("success"), Is.False);
            Assert.That(bad.Value<string>("error"), Does.Contain("Value format"));
        }

        [Test]
        public void ToolEnablesEmissionOnNamedMaterial()
        {
            Create();
            var result = Reply(ManageMaterial.HandleCommand(new JObject
            {
                ["action"] = "set_material_shader_property", ["materialPath"] = path,
                ["property"] = "_EmissionColor", ["value"] = new JArray(3, 0, 0, 1),
            }));
            Assert.That(result.Value<bool>("success"), Is.True, result.ToString());
            var mat = AssetDatabase.LoadAssetAtPath<UnityEngine.Material>(path);
            Assert.That(mat.IsKeywordEnabled("_EMISSION"), Is.True);
            var inspector = typeof(MaterialOps).GetMethod("TryValidateInspector", BindingFlags.NonPublic | BindingFlags.Static);
            var sample = new UnityEngine.Material(mat);
            try
            {
                bool validated = (bool)inspector.Invoke(null, new object[] { sample });
                TestContext.Out.WriteLine($"{UnityEngine.Application.unityVersion}: {mat.shader.name} shader GUI validation invoked = {validated}");
            }
            finally { UnityEngine.Object.DestroyImmediate(sample); }
        }

        [TestCase(true)]
        [TestCase(false)]
        public void DirectPropertyWinsAndValidationPreservesValues(bool directFirst)
        {
            Create();
            var props = new JObject
            {
                ["_ZWrite"] = 0, ["_EmissionColor"] = new JArray(2, 0, 0, 1),
            };
            var legacy = new JProperty("float", new JObject { ["name"] = "_Metallic", ["value"] = 0.25f });
            if (directFirst) { props.Add("_Metallic", 0.75f); props.Add(legacy); }
            else { props.Add(legacy); props.Add("_Metallic", 0.75f); }
            var response = Reply(ManageAsset.HandleCommand(new JObject
            {
                ["action"] = "modify", ["path"] = path, ["properties"] = props,
            }));
            Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
            var material = AssetDatabase.LoadAssetAtPath<Material>(path);
            Assert.That(material.GetFloat("_Metallic"), Is.EqualTo(0.75f), response.ToString());
            Assert.That(material.GetColor("_EmissionColor").r, Is.EqualTo(2f).Within(0.0001f), response.ToString());
            Assert.That(material.IsKeywordEnabled("_EMISSION"), Is.True);
            var rejection = response["data"]?["not_applied"]?.First;
            if (material.GetFloat("_ZWrite") == 0f)
                Assert.That(rejection, Is.Null, response.ToString());
            else
            {
                Assert.That(rejection?["property"]?.Value<string>(), Is.EqualTo("_ZWrite"), response.ToString());
                Assert.That(rejection?["reason"]?.Value<string>(), Is.EqualTo("value_did_not_stick"));
            }
        }

        [Test]
        public void CreateReportsBlendValuesThatUnityChangesDuringSave()
        {
            var response = Reply(ManageMaterial.HandleCommand(new JObject
            {
                ["action"] = "create", ["materialPath"] = path, ["shader"] = shader,
                ["properties"] = new JObject { ["_SrcBlend"] = 5, ["_DstBlend"] = 10, ["_ZWrite"] = 0 },
            }));
            AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceUpdate);
            var material = AssetDatabase.LoadAssetAtPath<Material>(path);
            Assert.That(material, Is.Not.Null, response.ToString());
            foreach (var property in new[] { ("_SrcBlend", 5f), ("_DstBlend", 10f), ("_ZWrite", 0f) })
            {
                bool kept = material.GetFloat(property.Item1) == property.Item2;
                var rejected = response["data"]?["not_applied"] as JArray;
                Assert.That(rejected?.OfType<JObject>().Any(item => item.Value<string>("property") == property.Item1
                    && item.Value<string>("reason") == "value_did_not_stick") ?? false, Is.EqualTo(!kept), response.ToString());
            }
            // The material exists, so a failure here would make the caller create it again.
            Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
        }

        [Test]
        public void SaveTimeRewriteIsRestoredInTheReimportedFile()
        {
            var material = new Material(MaterialOps.FindRequestedShader(shader));
            const float requested = 0.75f;
            bool success = MaterialOps.ApplyProperties(material, new JObject { ["_Metallic"] = requested },
                UnityJsonSerializer.Instance, out var notApplied, persist: () =>
                {
                    AssetDatabase.CreateAsset(material, path);
                    // Simulate a save-time shader validation that rewrites the requested value.
                    material.SetFloat("_Metallic", 0.25f);
                    MaterialOps.Save(material);
                });

            Assert.That(success, Is.True, notApplied.ToString());
            Assert.That(notApplied, Is.Empty);
            var saved = ImportSavedCopy();
            Assert.That(saved.GetFloat("_Metallic"), Is.EqualTo(requested));
        }

        [TestCase(true)]
        [TestCase(false)]
        public void CreateReportsUnknownShaderAndUsesTheReportedFallback(bool viaMaterialTool)
        {
            const string missing = "Tests/ThisShaderIsMissing";
            var args = new JObject
            {
                ["action"] = "create", ["path"] = path, ["materialPath"] = path, ["assetType"] = "material",
                ["shader"] = missing,
                ["properties"] = viaMaterialTool ? new JObject() : new JObject { ["shader"] = missing },
            };
            var response = Reply(viaMaterialTool ? ManageMaterial.HandleCommand(args) : ManageAsset.HandleCommand(args));
            Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
            var entry = response["data"]?["not_applied"]?.Single();
            Assert.That(entry?.Value<string>("reason"), Is.EqualTo("missing_shader"), response.ToString());
            Assert.That(entry?.Value<string>("requested"), Is.EqualTo(missing));
            AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceUpdate);
            var saved = AssetDatabase.LoadAssetAtPath<Material>(path);
            Assert.That(response.Value<string>("message"), Does.Contain($"shader {saved.shader.name}"));
        }

        [TestCase("set_material_shader_property")]
        [TestCase("set_material_color")]
        [TestCase("set_renderer_color")]
        public void SingleSettersSaveOnlyTheTargetAndSupportUndo(string action)
        {
            Create();
            var material = AssetDatabase.LoadAssetAtPath<Material>(path);
            var unrelated = new Material(material);
            string unrelatedPath = path.Replace(".mat", "-other.mat");
            var wall = GameObject.CreatePrimitive(PrimitiveType.Cube);
            wall.name = "PersistentMaterialTarget";
            wall.GetComponent<Renderer>().sharedMaterial = material;
            try
            {
                AssetDatabase.CreateAsset(unrelated, unrelatedPath);
                var cleanFile = File.ReadAllBytes(unrelatedPath);
                unrelated.SetFloat("_Metallic", 0.95f);
                EditorUtility.SetDirty(unrelated);

                var originalColor = material.color;
                var originalMetallic = material.GetFloat("_Metallic");
                var bytes = File.ReadAllBytes(path);
                var request = new JObject
                {
                    ["action"] = action, ["materialPath"] = path, ["property"] = "_Metallic", ["value"] = 0.37f,
                    ["target"] = wall.name, ["mode"] = "shared", ["color"] = new JArray(1, 0, 0, 1),
                };
                if (action == "set_material_color") request.Remove("property");
                Undo.IncrementCurrentGroup();
                var response = Reply(ManageMaterial.HandleCommand(request));
                Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
                Assert.That(File.ReadAllBytes(path), Is.Not.EqualTo(bytes));
                Assert.That(File.ReadAllBytes(unrelatedPath), Is.EqualTo(cleanFile));
                Assert.That(EditorUtility.IsDirty(material), Is.False);
                Assert.That(EditorUtility.IsDirty(unrelated), Is.True);

                Undo.FlushUndoRecordObjects();
                Undo.PerformUndo();
                Assert.That(material.color, Is.EqualTo(originalColor));
                Assert.That(material.GetFloat("_Metallic"), Is.EqualTo(originalMetallic));

                var saved = ImportSavedCopy();
                if (action == "set_material_shader_property")
                    Assert.That(saved.GetFloat("_Metallic"), Is.EqualTo(0.37f));
                else
                    Assert.That(saved.color, Is.EqualTo(Color.red));
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(wall);
                AssetDatabase.DeleteAsset(unrelatedPath);
            }
        }

        [Test]
        public void ExplicitUnknownShaderLeavesExistingShaderInPlace()
        {
            Create();
            var material = AssetDatabase.LoadAssetAtPath<Material>(path);
            var original = material.shader;
            const string missing = "Tests/ThisShaderIsMissing";
            var response = Reply(ManageAsset.HandleCommand(new JObject
            {
                ["action"] = "modify", ["path"] = path, ["properties"] = new JObject { ["shader"] = missing },
            }));
            Assert.That(response.Value<bool>("success"), Is.False);
            Assert.That(response["data"]?["not_applied"]?[0]?["requested"]?.Value<string>(), Is.EqualTo(missing));
            Assert.That(material.shader, Is.SameAs(original));
        }

        [Test]
        public void CreateUniqueLeavesAnotherObjectsMaterialAlone()
        {
            var wall = GameObject.CreatePrimitive(PrimitiveType.Cube);
            string made = null, first = null;
            try
            {
                wall.name = "NotAppliedWall";
                var request = new JObject
                {
                    ["action"] = "set_renderer_color", ["target"] = "NotAppliedWall", ["mode"] = "create_unique",
                    ["color"] = new JArray(1, 0, 0, 1),
                };
                first = Reply(ManageMaterial.HandleCommand(request))["data"].Value<string>("materialPath");
                var owned = AssetDatabase.LoadAssetAtPath<Material>(first);
                request["color"] = new JArray(0, 0, 1, 1);
                Assert.That(Reply(ManageMaterial.HandleCommand(request))["data"].Value<string>("materialPath"), Is.EqualTo(first));
                Assert.That(owned.color, Is.EqualTo(Color.blue));

                // A later session can give a new object the ID in this file name.
                wall.GetComponent<Renderer>().sharedMaterial = null;
                request["color"] = new JArray(0, 1, 0, 1);
                made = Reply(ManageMaterial.HandleCommand(request))["data"].Value<string>("materialPath");
                Assert.That(made, Is.Not.EqualTo(first));
                Assert.That(owned.color, Is.EqualTo(Color.blue));
                Assert.That(wall.GetComponent<Renderer>().sharedMaterial.color, Is.EqualTo(Color.green));
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(wall);
                foreach (var file in new[] { first, made }) if (file != null) AssetDatabase.DeleteAsset(file);
            }
        }

        private string SavedCopyPath => path.Replace(".mat", "-saved.mat");

        private Material ImportSavedCopy()
        {
            // A new asset identity forces Unity to read the file even when the original is dirty in memory.
            File.Copy(path, SavedCopyPath);
            AssetDatabase.ImportAsset(SavedCopyPath, ImportAssetOptions.ForceSynchronousImport);
            return AssetDatabase.LoadAssetAtPath<Material>(SavedCopyPath);
        }

        private void Create()
        {
            var result = Reply(ManageMaterial.HandleCommand(new JObject
            {
                ["action"] = "create", ["materialPath"] = path, ["shader"] = shader,
            }));
            Assert.That(result.Value<bool>("success"), Is.True, result.ToString());
        }

        private static void IsPartial(JObject result)
        {
            Assert.That(result.Value<bool>("success"), Is.True, result.ToString());
            Assert.That(result.Value<string>("message"), Does.Contain("not applied"));
            HasRejections(result);
        }

        private static void HasRejections(JObject result)
        {
            var entries = (JArray)result["data"]?["not_applied"];
            Assert.That(entries, Is.Not.Null, result.ToString());
            Assert.That(entries.Count, Is.EqualTo(2));
            Assert.That(entries[0].Value<string>("property"), Is.EqualTo("_Metalic"));
            Assert.That(entries[0]["close"]?.ToString(), Does.Contain("_Metallic"));
            Assert.That(entries[1].Value<string>("property"), Is.EqualTo("_Glossiness"));
            Assert.That(entries[1].Value<string>("reason"), Is.EqualTo("bad_value"));
        }

        private static JObject Reply(object result) => JObject.FromObject(result);
    }
}
