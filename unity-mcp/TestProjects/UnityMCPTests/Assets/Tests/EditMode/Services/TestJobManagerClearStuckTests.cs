using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using NUnit.Framework;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Services;
using UnityEditor;
using UnityEngine;

namespace MCPForUnityTests.Editor.Services
{
    /// <summary>
    /// clear_stuck must release only a stuck or orphaned job, never one that is still progressing.
    /// Jobs are inserted through the private state because StartJob triggers a real test run.
    /// </summary>
    public class TestJobManagerClearStuckTests
    {
        private const string JobId = "test-clear-stuck-job";

        private FieldInfo _jobsField;
        private FieldInfo _currentJobIdField;
        private MethodInfo _persistMethod;
        private string _originalJobId;
        private Func<bool> _originalRunIsAlive;

        [SetUp]
        public void SetUp()
        {
            var managerType = typeof(TestJobManager);
            _jobsField = managerType.GetField("Jobs", BindingFlags.NonPublic | BindingFlags.Static);
            _currentJobIdField = managerType.GetField("_currentJobId", BindingFlags.NonPublic | BindingFlags.Static);
            _persistMethod = managerType.GetMethod("PersistToSessionState", BindingFlags.NonPublic | BindingFlags.Static);
            Assert.NotNull(_jobsField);
            Assert.NotNull(_currentJobIdField);
            Assert.NotNull(_persistMethod);
            _originalJobId = _currentJobIdField.GetValue(null) as string;
            _originalRunIsAlive = TestJobManager.RunIsAlive;
            // This fixture may itself run as an MCP test job, when the real Test Runner is running.
            TestJobManager.RunIsAlive = () => false;
        }

        [TearDown]
        public void TearDown()
        {
            TestJobManager.RunIsAlive = _originalRunIsAlive;
            _currentJobIdField.SetValue(null, _originalJobId);
            (_jobsField.GetValue(null) as IDictionary)?.Remove(JobId);
            _persistMethod.Invoke(null, new object[] { true });
        }

        private TestJob InsertRunningJob(long quietMs, int? totalTests, long? currentTestAgeMs = null, long initTimeoutMs = 0)
        {
            long now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var job = new TestJob
            {
                JobId = JobId,
                Status = TestJobStatus.Running,
                Mode = "EditMode",
                StartedUnixMs = now - Math.Max(quietMs, currentTestAgeMs ?? 0) - 1000,
                LastUpdateUnixMs = now - quietMs,
                TotalTests = totalTests,
                CurrentTestFullName = currentTestAgeMs.HasValue ? "Some.Test" : null,
                CurrentTestStartedUnixMs = currentTestAgeMs.HasValue ? now - currentTestAgeMs.Value : (long?)null,
                FailuresSoFar = new List<TestJobFailure>(),
                InitTimeoutMs = initTimeoutMs
            };
            ((IDictionary)_jobsField.GetValue(null))[JobId] = job;
            _currentJobIdField.SetValue(null, JobId);
            return job;
        }

        [TestCase(false, false)]
        [TestCase(false, true)]
        [TestCase(true, false)]
        [TestCase(true, true)]
        public void ReleasingSlot_PreservesRunnerAndOnlyKeepsGuardDuringPlay(bool orphan, bool playing)
        {
            var originalPlaying = TestJobManager.PlayingOrEnteringPlayMode;
            var jobs = (Dictionary<string, TestJob>)_jobsField.GetValue(null);
            var savedJobs = new Dictionary<string, TestJob>(jobs);
            var finished = TestRunStatus.FinishedUnixMs;
            bool background = Application.runInBackground;
            try
            {
                // Restore clears the dictionary and discards results of unrelated jobs.
                jobs.Clear();
                InsertRunningJob(quietMs: 6 * 60_000, totalTests: 3).Mode = "PlayMode";
                TestJobManager.PlayingOrEnteringPlayMode = () => playing;
                PlayModeFocusGuard.SetTestRun(true);
                if (orphan)
                {
                    _persistMethod.Invoke(null, new object[] { true });
                    typeof(TestJobManager).GetMethod("TryRestoreFromSessionState", BindingFlags.NonPublic | BindingFlags.Static)
                        .Invoke(null, null);
                }
                else
                {
                    Assert.AreEqual(TestJobManager.ClearStuckOutcome.Cleared, TestJobManager.ClearStuckJob(out _, out _));
                }

                Assert.IsNull(TestJobManager.CurrentJobId);
                Assert.AreEqual(TestJobStatus.Failed, jobs[JobId].Status);
                Application.runInBackground = false;
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredPlayMode, active: true);
                Assert.AreEqual(playing, Application.runInBackground);
                Assert.AreEqual(finished, TestRunStatus.FinishedUnixMs);
            }
            finally
            {
                TestJobManager.PlayingOrEnteringPlayMode = originalPlaying;
                PlayModeFocusGuard.SetTestRun(false);
                Application.runInBackground = background;
                jobs.Clear();
                foreach (var entry in savedJobs) jobs.Add(entry.Key, entry.Value);
            }
        }

        [Test]
        public void ProgressingJob_IsLeftRunning()
        {
            var job = InsertRunningJob(quietMs: 5_000, totalTests: 3, currentTestAgeMs: 5_000);

            var outcome = TestJobManager.ClearStuckJob(out string jobId, out long quietMs);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.StillProgressing, outcome);
            Assert.AreEqual(JobId, jobId);
            Assert.GreaterOrEqual(quietMs, 5_000);
            Assert.AreEqual(TestJobStatus.Running, job.Status);
            Assert.AreEqual(JobId, TestJobManager.CurrentJobId);
        }

        [Test]
        public void InitializingJob_WithinItsInitTimeout_IsLeftRunning()
        {
            var job = InsertRunningJob(quietMs: 90_000, totalTests: null, initTimeoutMs: 120_000);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.StillProgressing, outcome);
            Assert.AreEqual(TestJobStatus.Running, job.Status);
            Assert.AreEqual(JobId, TestJobManager.CurrentJobId);
        }

        [Test]
        public void JobWithoutProgress_IsCleared()
        {
            var job = InsertRunningJob(quietMs: 90_000, totalTests: 3);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.Cleared, outcome);
            Assert.AreEqual(TestJobStatus.Failed, job.Status);
            Assert.IsNull(TestJobManager.CurrentJobId);
        }

        [Test]
        public void InitializingJob_PastItsInitTimeout_IsCleared()
        {
            var job = InsertRunningJob(quietMs: 130_000, totalTests: null, initTimeoutMs: 120_000);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.Cleared, outcome);
            Assert.AreEqual(TestJobStatus.Failed, job.Status);
            Assert.IsNull(TestJobManager.CurrentJobId);
        }

        [Test]
        public void LongTest_WhileTheRunIsStillRunning_IsLeftRunning()
        {
            // Measured: an 80 s UnityTest was released at 62 s while the Test Runner still ran it.
            TestJobManager.RunIsAlive = () => true;
            var job = InsertRunningJob(quietMs: 90_000, totalTests: 3, currentTestAgeMs: 90_000);

            var outcome = TestJobManager.ClearStuckJob(out string jobId, out long quietMs);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.StillProgressing, outcome);
            Assert.AreEqual(JobId, jobId);
            Assert.GreaterOrEqual(quietMs, 90_000);
            Assert.AreEqual(TestJobStatus.Running, job.Status);
            Assert.AreEqual(JobId, TestJobManager.CurrentJobId);
        }

        [Test]
        public void SilentJob_WhileTheRunIsStillRunning_IsClearedAfterFiveMinutes()
        {
            TestJobManager.RunIsAlive = () => true;
            var job = InsertRunningJob(quietMs: 6 * 60_000, totalTests: 3, currentTestAgeMs: 6 * 60_000);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.Cleared, outcome);
            Assert.AreEqual(TestJobStatus.Failed, job.Status);
        }

        [Test]
        public void JobTheTestRunnerNoLongerRuns_IsClearedAfterAMinuteOfSilence()
        {
            TestJobManager.RunIsAlive = () => false;
            var job = InsertRunningJob(quietMs: 70_000, totalTests: 3, currentTestAgeMs: 70_000);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.Cleared, outcome);
            Assert.AreEqual(TestJobStatus.Failed, job.Status);
        }

        [Test]
        public void FinishedLongTest_DoesNotMakeAProgressingJobStuck()
        {
            // A finished leaf keeps its start time as the "current" test until the next one starts.
            var job = InsertRunningJob(quietMs: 1_000, totalTests: 3, currentTestAgeMs: 70_000);

            var outcome = TestJobManager.ClearStuckJob(out _, out _);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.StillProgressing, outcome);
            Assert.AreEqual(TestJobStatus.Running, job.Status);
        }

        [Test]
        public void NoCurrentJob_ReportsNoJob()
        {
            _currentJobIdField.SetValue(null, null);

            Assert.AreEqual(TestJobManager.ClearStuckOutcome.NoJob, TestJobManager.ClearStuckJob(out _, out _));
        }
    }
}
