using System;
using System.Reflection;
using System.Threading.Tasks;
using MCPForUnity.Editor.Tools;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Editor.Tools.SceneVisits;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.TestTools;
using System.Collections;
using Object = UnityEngine.Object;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public sealed class CaptureFailureTests
    {
        private const BindingFlags Static = BindingFlags.Static | BindingFlags.NonPublic;
        private static FieldInfo RenderSeam =>
            typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender").GetField("RenderFrame", Static);

        [Test]
        public void SceneVisitKeepsTheSavedEditWhenThePictureFails()
        {
            const string path = "Assets/CaptureFailureTestScene.unity";
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            new GameObject("Visit camera", typeof(Camera)).tag = "MainCamera";
            GameObject.CreatePrimitive(PrimitiveType.Cube).name = "Visit cube";
            Assert.That(EditorSceneManager.SaveScene(scene, path), Is.True);
            var seam = RenderSeam;
            var previous = seam.GetValue(null);
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => { }));
                string id = $"capture-test-{Guid.NewGuid():N}";
                var reply = (JObject)SceneVisitCommand.HandleCommand(new JObject
                {
                    ["requestId"] = id,
                    ["action"] = "edit",
                    ["target"] = path,
                    ["steps"] = JArray.Parse(@"[{'tool':'manage_gameobject','params':
                        {'action':'modify','target':'Visit cube','position':[5,0,0]}}]"),
                });
                Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
                Assert.That(reply["data"].Value<bool>("saved"), Is.True);
                Assert.That(reply["data"].Value<string>("capture_error"), Does.StartWith("No picture"));
                Assert.That(reply["data"]["imageBase64"], Is.Null);
                EditorSceneManager.OpenScene(path, OpenSceneMode.Single);
                Assert.That(GameObject.Find("Visit cube").transform.position.x, Is.EqualTo(5));
                var status = (JObject)SceneVisitCommand.HandleCommand(new JObject { ["action"] = "status", ["requestId"] = id });
                Assert.That(status["data"]["reply"]["data"].Value<string>("capture_error"), Does.StartWith("No picture"));
            }
            finally { seam.SetValue(null, previous); }
        }

        [TestCase("surround", 6)]
        [TestCase("orbit", 4)]
        public void CameraSheetMarksAFailedFirstTileAndReleasesTextures(string batch, int count)
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            GameObject.CreatePrimitive(PrimitiveType.Cube);
            var seam = RenderSeam;
            var previous = (Action<Camera, RenderTexture>)seam.GetValue(null);
            try
            {
                string first = null;
                seam.SetValue(null, (Action<Camera, RenderTexture>)((camera, destination) =>
                {
                    string point = camera.transform.position.ToString("F3");
                    first ??= point;
                    if (point != first) previous(camera, destination);
                }));
                int textures = Resources.FindObjectsOfTypeAll<Texture2D>().Length;
                var reply = JObject.FromObject(ManageScene.HandleCommand(JObject.Parse($@"{{
                    'action':'screenshot', 'batch':'{batch}', 'max_resolution':64,
                    'orbit_angles':4, 'orbit_elevations':[0] }}")));
                Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
                var shots = (JArray)reply["data"]["shots"];
                Assert.That(shots.Count, Is.EqualTo(count));
                Assert.That(shots[0].Value<string>("error"), Does.StartWith("No picture"));
                for (int i = 1; i < shots.Count; i++) Assert.That(shots[i]["error"], Is.Null);
                Assert.That(Resources.FindObjectsOfTypeAll<Texture2D>().Length, Is.EqualTo(textures));
                var image = new Texture2D(2, 2);
                try
                {
                    Assert.That(image.LoadImage(Convert.FromBase64String(reply["data"].Value<string>("imageBase64"))), Is.True);
                    Assert.That(image.width, Is.GreaterThan(64));
                }
                finally { Object.DestroyImmediate(image); }
            }
            finally { seam.SetValue(null, previous); }
        }

        [UnityTest]
        public IEnumerator PlayStepKeepsEarlierRowsWhenItsLastCaptureFails()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            new GameObject("Play camera", typeof(Camera)).tag = "MainCamera";
            yield return new EnterPlayMode();

            var seam = RenderSeam;
            var previous = seam.GetValue(null);
            JObject reply;
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => { }));
                var stepper = typeof(PlaytestStepper);
                var runType = stepper.GetNestedType("Run", BindingFlags.NonPublic);
                var run = Activator.CreateInstance(runType, true);
                var specField = runType.GetField("Spec");
                var spec = Activator.CreateInstance(specField.FieldType, true);
                spec.GetType().GetField("CaptureEnd").SetValue(spec, true);
                specField.SetValue(run, spec);
                var completion = new TaskCompletionSource<JObject>();
                runType.GetField("Tcs").SetValue(run, completion);
                var earlier = new JObject { ["frame"] = 1, ["path"] = "earlier.png" };
                ((JArray)runType.GetField("Captures").GetValue(run)).Add(earlier);
                stepper.GetField("s_Run", Static).SetValue(null, run);
                stepper.GetMethod("Complete", Static).Invoke(null, new object[] { "frames", null });
                reply = completion.Task.Result;
            }
            finally { seam.SetValue(null, previous); }

            yield return new ExitPlayMode();
            Assert.That(reply.Value<string>("stopped_by"), Is.EqualTo("frames"));
            Assert.That(reply["result_error"], Is.Null);
            var captures = (JArray)reply["captures"];
            Assert.That(captures.Count, Is.EqualTo(2));
            Assert.That(captures[0].Value<string>("path"), Is.EqualTo("earlier.png"));
            Assert.That(captures[1].Value<string>("error"), Does.StartWith("No picture"));
            Assert.That(reply["image"], Is.Null);
        }

        [UnityTest]
        public IEnumerator UnnamedPlayModeScreenshotProvesItsCameraFallback()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            new GameObject("Play camera", typeof(Camera)).tag = "MainCamera";
            yield return new EnterPlayMode();
            ScreenshotWithoutCaptureModule();
            yield return new ExitPlayMode();
        }

        // Entering Play mode can reload the domain, which drops anything the test captured before it.
        private static void ScreenshotWithoutCaptureModule()
        {
            var availability = typeof(ScreenshotUtility).GetField("s_screenCaptureModuleAvailable", Static);
            var oldAvailability = availability.GetValue(null);
            var seam = RenderSeam;
            var previous = seam.GetValue(null);
            JObject reply;
            int renders = 0;
            try
            {
                availability.SetValue(null, false);
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => renders++));
                reply = JObject.FromObject(ManageScene.HandleCommand(JObject.Parse(
                    "{'action':'screenshot','include_image':true,'output_folder':'Library/GamachineCaptures'}")));
            }
            finally
            {
                seam.SetValue(null, previous);
                availability.SetValue(null, oldAvailability);
            }

            Assert.That(renders, Is.EqualTo(3));
            Assert.That(reply.Value<bool>("success"), Is.False);
            Assert.That(reply.Value<string>("error"), Does.Contain("No picture"));
        }
    }
}
