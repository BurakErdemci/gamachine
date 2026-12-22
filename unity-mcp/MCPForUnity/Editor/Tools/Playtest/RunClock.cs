using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Linq;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.Compilation;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal sealed class RunClock : IDisposable
    {
        private const int MinimumFrames = 60; // A tail estimate from fewer than a second at 60 Hz is fragile.
        private const int MaximumSamples = 432000; // Capacity for thirty minutes at 240 Hz.
        private const int TimingWarmup = 8; // FrameTimingManager delivers completed GPU results several frames late.
        private const double NoticeableCpu = 0.025;
        private const double UntrustedCpu = 0.25;
        private static RunClock s_Active;

        private struct ProcessTime
        {
            public string Name;
            public long Started;
            public double CpuSeconds;
        }

        private readonly double[] wall;
        private readonly double[] gpu;
        private readonly FrameTiming[] timing = new FrameTiming[1];
        private readonly Dictionary<int, ProcessTime> processes = new Dictionary<int, ProcessTime>();
        private readonly int ownPid;
        private readonly long processStart, processStartUtc;
        private readonly bool timingEnabled;
        private int wallCount, gpuCount, spanFrames;
        private ulong lastTiming;
        private long frameStart;
        private bool assetActivity, disposed;

        internal RunClock(int frameBudget)
        {
            int capacity = Math.Min(MaximumSamples, frameBudget);
            wall = new double[capacity];
            gpu = new double[capacity];
#if UNITY_2022_2_OR_NEWER
            timingEnabled = FrameTimingManager.IsFeatureEnabled();
#else
            timingEnabled = true;
#endif
            using (var own = Process.GetCurrentProcess()) ownPid = own.Id;
            processStartUtc = DateTime.UtcNow.Ticks;
            processStart = Stopwatch.GetTimestamp();
            foreach (var p in AllProcesses())
            {
                using (p)
                    if (p.Id != ownPid && TryRead(p, out var sample)) processes[p.Id] = sample;
            }
            assetActivity = EditorApplication.isCompiling || EditorApplication.isUpdating;
            s_Active = this;
            CompilationPipeline.compilationStarted += MarkCompilation;
        }

        internal void BeginFrame() => frameStart = Stopwatch.GetTimestamp();

        internal void EndFrame()
        {
            double elapsed = Math.Max(0, Stopwatch.GetTimestamp() - frameStart - PlaytestDriver.ObservationTicks)
                * 1000.0 / Stopwatch.Frequency;
            if (wallCount < wall.Length) wall[wallCount++] = elapsed;
            if (!timingEnabled) return;

            FrameTimingManager.CaptureFrameTimings();
            spanFrames++;
            if (FrameTimingManager.GetLatestTimings(1, timing) == 0) return;
            FrameTiming sample = timing[0];
            ulong stamp = sample.cpuTimeFrameComplete;
            if (stamp == 0 || stamp == lastTiming) return;
            lastTiming = stamp;
            if (spanFrames > TimingWarmup && sample.gpuFrameTime > 0 && !double.IsInfinity(sample.gpuFrameTime)
                && gpuCount < gpu.Length)
                gpu[gpuCount++] = sample.gpuFrameTime;
        }

        internal void Pause() => spanFrames = 0;

        private void MarkCompilation(object _) => assetActivity = true;
        internal static void MarkImport()
        {
            if (s_Active != null) s_Active.assetActivity = true;
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            CompilationPipeline.compilationStarted -= MarkCompilation;
            if (s_Active == this) s_Active = null;
        }

        internal void Report(JObject row)
        {
            double elapsed = (Stopwatch.GetTimestamp() - processStart) / (double)Stopwatch.Frequency;
            Dispose();
            row["frame_ms"] = Statistics(wall, wallCount, "editor_frame_wall");
            if (gpuCount > 0)
                row["frame_ms"]["gpu"] = Statistics(gpu, gpuCount, "frame_timing_gpu");

            var cpu = new Dictionary<string, double>(StringComparer.OrdinalIgnoreCase);
            foreach (var p in AllProcesses())
            {
                using (p)
                {
                    if (p.Id == ownPid || elapsed <= 0 || !TryRead(p, out var end)) continue;
                    double priorCpu;
                    if (processes.TryGetValue(p.Id, out var start) && start.Started == end.Started)
                        priorCpu = start.CpuSeconds;
                    else if (end.Started >= processStartUtc)
                        priorCpu = 0;
                    else
                        continue;
                    if (end.CpuSeconds <= priorCpu) continue;
                    cpu.TryGetValue(end.Name, out double share);
                    cpu[end.Name] = share + (end.CpuSeconds - priorCpu) / (elapsed * Environment.ProcessorCount);
                }
            }

            var names = cpu.Where(p => p.Value >= NoticeableCpu).OrderByDescending(p => p.Value)
                .ThenBy(p => p.Key, StringComparer.Ordinal).Take(5).Select(p => p.Key).ToArray();
            if (names.Length > 0) row["busy_with"] = new JArray(names);

            string reason = null;
            if (assetActivity) reason = "Unity compiled scripts or imported assets during the run.";
            else if (cpu.Values.Sum() > UntrustedCpu) reason = "Other processes used more than a quarter of the machine's CPU during the run.";
            else if (wallCount < MinimumFrames) reason = $"Only {wallCount} played frames were measured; at least {MinimumFrames} are needed.";
            if (reason != null)
            {
                row["trust"] = false;
                row["trust_reason"] = reason;
            }
        }

        internal static JObject Statistics(double[] samples, int count, string source)
        {
            var result = new JObject { ["median"] = JValue.CreateNull(), ["slowest_1_percent"] = JValue.CreateNull(), ["source"] = source };
            if (count == 0) return result;

            Array.Sort(samples, 0, count);
            double median = (samples[(count - 1) / 2] + samples[count / 2]) * 0.5;
            int tail = Math.Max(1, (int)Math.Ceiling(count * 0.01));
            double sum = 0;
            for (int i = count - tail; i < count; i++) sum += samples[i];
            result["median"] = Math.Round(median, 3);
            result["slowest_1_percent"] = Math.Round(sum / tail, 3);
            return result;
        }

        private static Process[] AllProcesses()
        {
            try { return Process.GetProcesses(); }
            catch (Exception ex) when (ex is Win32Exception || ex is InvalidOperationException || ex is NotSupportedException)
            {
                return Array.Empty<Process>();
            }
        }

        private static bool TryRead(Process process, out ProcessTime sample)
        {
            sample = default;
            try
            {
                sample.Name = process.ProcessName;
                sample.Started = process.StartTime.ToUniversalTime().Ticks;
                sample.CpuSeconds = process.TotalProcessorTime.TotalSeconds;
                return !string.IsNullOrEmpty(sample.Name);
            }
            catch (Exception ex) when (ex is Win32Exception || ex is InvalidOperationException
                || ex is NotSupportedException || ex is UnauthorizedAccessException)
            {
                return false;
            }
        }
    }

    internal sealed class RunClockAssetObserver : AssetPostprocessor
    {
        private static void OnPostprocessAllAssets(string[] imported, string[] deleted, string[] moved, string[] movedFrom)
        {
            if (imported.Length + deleted.Length + moved.Length > 0) RunClock.MarkImport();
        }
    }
}
