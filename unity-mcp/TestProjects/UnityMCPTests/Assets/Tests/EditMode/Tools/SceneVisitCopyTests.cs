using System.Collections.Generic;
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
            byte[] original = File.ReadAllBytes(source);
            byte[] meta = File.ReadAllBytes(source + ".meta");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(copy, Create("Second"))));
            byte[] bytes = File.ReadAllBytes(copy);

            var reply = Call(Request("publish", copy));
            Succeeds(reply);
            string backup = (string)reply["data"]["backup"];
            Assert.That(backup, Does.Match("^Library/Gamachine/scene-backups/" + guid + "-[^/]+[.]unity$"));
            CollectionAssert.AreEqual(original, File.ReadAllBytes(backup));

            Assert.IsFalse(File.Exists(copy));
            Assert.AreEqual(guid, AssetDatabase.AssetPathToGUID(source));
            CollectionAssert.AreEqual(meta, File.ReadAllBytes(source + ".meta"));
            CollectionAssert.AreEqual(bytes, File.ReadAllBytes(source));
        }

        [Test]
        public void PublishKeepsTheTenNewestBackupsAcrossSources()
        {
            var paths = new List<string>();
            string sourceA = MakeScene("SourceA", "A");
            string sourceB = MakeScene("SourceB", "B");
            for (int i = 0; i < 11; i++)
            {
                string source = i % 2 == 0 ? sourceA : sourceB;
                string copy = MakeCopy(source);
                var reply = Call(Request("publish", copy));
                Succeeds(reply);
                paths.Add((string)reply["data"]["backup"]);
            }

            Assert.IsFalse(File.Exists(paths[0]));
            Assert.That(paths.Skip(1).All(File.Exists), Is.True);
            Assert.AreEqual(10, Directory.GetFiles(Path.GetDirectoryName(paths[1]), "*.unity").Length);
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
        public void Discard_RefusesWhenCopyIsOpen()
        {
            string source = MakeScene("Source", "Original");
            string copy = MakeCopy(source);
            byte[] before = File.ReadAllBytes(copy);
            var opened = EditorSceneManager.OpenScene(copy, OpenSceneMode.Additive);
            Assert.IsFalse(opened.isDirty);

            var request = Request("discard", copy);
            var reply = Call(request);
            Refused(reply, "open_in_editor");
            Assert.That((string)reply["message"], Does.Contain(copy));
            Assert.IsTrue(opened.isLoaded);
            CollectionAssert.AreEqual(before, File.ReadAllBytes(copy));

            Assert.IsTrue(EditorSceneManager.CloseScene(opened, true));
            Succeeds(Call(request));
            Assert.IsFalse(File.Exists(copy));
        }

        [Test]
        public void Publish_RefusesWhenCopyIsOpen()
        {
            string source = MakeScene("Source", "Original");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(copy, Create("New"))));
            byte[] sourceBefore = File.ReadAllBytes(source);
            byte[] copyBefore = File.ReadAllBytes(copy);
            var opened = Open(copy);
            Assert.IsFalse(opened.isDirty);

            var request = Request("publish", copy);
            var reply = Call(request);
            Refused(reply, "open_in_editor");
            Assert.That((string)reply["message"], Does.Contain(copy));
            Assert.IsTrue(opened.isLoaded);
            CollectionAssert.AreEqual(sourceBefore, File.ReadAllBytes(source));
            CollectionAssert.AreEqual(copyBefore, File.ReadAllBytes(copy));

            Open(UserScene);
            Succeeds(Call(request));
            CollectionAssert.AreEqual(copyBefore, File.ReadAllBytes(source));
            Assert.IsFalse(File.Exists(copy));
        }

        [Test]
        public void PublishKeepsTheCopyWhenItsOutcomeCannotBeStored()
        {
            string source = MakeScene("Source", "Original");
            string copy = MakeCopy(source);
            Succeeds(Call(EditRequest(copy, Create("New"))));
            byte[] sourceBefore = File.ReadAllBytes(source);
            byte[] copyBefore = File.ReadAllBytes(copy);

            var request = Request("publish", copy);
            // Readable but not replaceable, like a scanner holding the file.
            using (new FileStream("Library/Gamachine/scene-visits.json", FileMode.Open, FileAccess.Read, FileShare.Read))
                Assert.IsFalse((bool)Call(request)["success"]);
            CollectionAssert.AreEqual(sourceBefore, File.ReadAllBytes(source));
            CollectionAssert.AreEqual(copyBefore, File.ReadAllBytes(copy));

            Succeeds(Call(request));
            CollectionAssert.AreEqual(copyBefore, File.ReadAllBytes(source));
            Assert.IsFalse(File.Exists(copy));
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
