using System.IO;
using System.Linq;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace MCPForUnityTests.Editor.Tools
{
    public class SceneVisitCopyTests : SceneVisitFixture
    {
        private string MakeCopy(string source)
        {
            string copy = Folder + "/Copy.unity";
            var request = Request("copy", copy);
            request["source"] = source;
            Succeeds(Call(request));
            Assert.IsTrue(File.Exists(copy));
            CollectionAssert.AreEqual(File.ReadAllBytes(source), File.ReadAllBytes(copy));
            return copy;
        }

        [Test]
        public void PublishUnchangedSourceReplacesBytesAndKeepsGuid()
        {
            string source = MakeScene("Source", "First");
            string guid = AssetDatabase.AssetPathToGUID(source);
            byte[] meta = File.ReadAllBytes(source + ".meta");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(copy, Create("Second"))));
            byte[] bytes = File.ReadAllBytes(copy);

            Succeeds(Call(Request("publish", copy)));

            Assert.IsFalse(File.Exists(copy));
            Assert.AreEqual(guid, AssetDatabase.AssetPathToGUID(source));
            CollectionAssert.AreEqual(meta, File.ReadAllBytes(source + ".meta"));
            CollectionAssert.AreEqual(bytes, File.ReadAllBytes(source));
        }

        [Test]
        public void PublishMergesChangesToDifferentObjects()
        {
            string source = MakeScene("Source", "First", "Second");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(source, Move("First", 12))));
            Succeeds(Call(EditRequest(copy, Move("Second", 24))));

            Succeeds(Call(Request("publish", copy)));

            var objects = Open(source).GetRootGameObjects().ToDictionary(obj => obj.name);
            Assert.AreEqual(new Vector3(12, 0, 0), objects["First"].transform.localPosition);
            Assert.AreEqual(new Vector3(24, 0, 0), objects["Second"].transform.localPosition);
            Assert.IsFalse(File.Exists(copy));
        }

        [Test]
        public void PublishConflictLeavesSourceAndCopyByteIdentical()
        {
            string source = MakeScene("Source", "First");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(source, Move("First", 12))));
            Succeeds(Call(EditRequest(copy, Move("First", 24))));
            byte[] sourceBefore = File.ReadAllBytes(source);
            byte[] copyBefore = File.ReadAllBytes(copy);

            Refused(Call(Request("publish", copy)), "conflict");

            CollectionAssert.AreEqual(sourceBefore, File.ReadAllBytes(source));
            CollectionAssert.AreEqual(copyBefore, File.ReadAllBytes(copy));
        }

        [Test]
        public void DiscardRefusesUnrecordedSceneButDeletesARecordedCopy()
        {
            string source = MakeScene("Source");
            byte[] before = File.ReadAllBytes(source);
            string copy = MakeCopy(source);
            Refused(Call(Request("discard", source)), "not_found");
            Succeeds(Call(Request("discard", copy)));
            Assert.IsFalse(File.Exists(copy));
            CollectionAssert.AreEqual(before, File.ReadAllBytes(source));
        }

        [Test]
        public void CopyRefusesDirtyOpenSource()
        {
            string source = MakeScene("Source", "Original");
            var opened = Open(source);
            new GameObject("Unsaved");
            EditorSceneManager.MarkSceneDirty(opened);
            string copy = Folder + "/NeverCopied.unity";
            var request = Request("copy", copy);
            request["source"] = source;

            Refused(Call(request), "user_unsaved");

            Assert.IsFalse(File.Exists(copy));
            Assert.IsTrue(opened.isDirty);
            Assert.IsNotNull(GameObject.Find("Unsaved"));
        }
    }
}
