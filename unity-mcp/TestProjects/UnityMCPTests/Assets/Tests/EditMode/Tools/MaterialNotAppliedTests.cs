using System;
using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;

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
