using System;
using System.Collections.Generic;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading;
using UnityEngine;

namespace MCPForUnity.Runtime.Playtest
{
    internal static class CaptureFolder
    {
        private const int ScanInterval = 20;
        private const int MaxFiles = 400;
        private const int TargetFiles = 300;
        private const long MaxBytes = 1_000_000_000;
        private const long TargetBytes = 750_000_000;
        private static readonly TimeSpan MinimumAge = TimeSpan.FromMinutes(30);
        private static readonly Regex OwnedName = new Regex(
            @"\A(?:.+_f-?[0-9]+(?:_[1-9][0-9]*)?\.png|playrun_[0-9a-f]{32}_sheet\.jpg|playreply_[0-9a-f]{32}\.json)\z",
            RegexOptions.CultureInvariant);
        private static int s_Writes;

        internal static void AfterWrite(string directory)
        {
            try
            {
                string captureDirectory = Path.Combine(Path.GetDirectoryName(Application.dataPath), "Library", "GamachineCaptures");
                var comparison = Path.DirectorySeparatorChar == '\\'
                    ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal;
                if (!string.Equals(Path.GetFullPath(directory), Path.GetFullPath(captureDirectory), comparison)) return;
                if (Interlocked.Increment(ref s_Writes) % ScanInterval != 1) return;
                Prune(captureDirectory, DateTime.UtcNow);
            }
            catch (Exception)
            {
                // Retention is best-effort and must never turn a written artifact into a failed write.
            }
        }

        private static void Prune(string directory, DateTime now)
        {
            var folder = new DirectoryInfo(directory);
            if (!IsOrdinaryDirectory(folder)) return;

            DateTime cutoff = now - MinimumAge;
            var candidates = new List<FileInfo>();
            int count = 0;
            long bytes = 0;
            foreach (var file in folder.EnumerateFiles())
            {
                if (!OwnedName.IsMatch(file.Name) || (file.Attributes & FileAttributes.ReparsePoint) != 0) continue;
                try
                {
                    bytes += file.Length;
                    count++;
                    if (file.LastWriteTimeUtc < cutoff) candidates.Add(file);
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }

            if (count <= MaxFiles && bytes <= MaxBytes) return;
            candidates.Sort((left, right) => left.LastWriteTimeUtc.CompareTo(right.LastWriteTimeUtc));
            foreach (var file in candidates)
            {
                if (count <= TargetFiles && bytes <= TargetBytes) break;
                if (!TryDelete(file, cutoff, out long length)) continue;
                bytes -= length;
                count--;
            }
        }

        private static bool IsOrdinaryDirectory(DirectoryInfo directory)
        {
            // Check ancestors first so even enumerating the folder cannot traverse a directory link.
            if (directory.Parent is DirectoryInfo parent && !IsOrdinaryDirectory(parent)) return false;
            return (directory.Attributes & FileAttributes.ReparsePoint) == 0;
        }

        private static bool TryDelete(FileInfo file, DateTime cutoff, out long length)
        {
            length = 0;
            try
            {
                file.Refresh();
                if (!file.Exists || (file.Attributes & FileAttributes.ReparsePoint) != 0 || file.LastWriteTimeUtc >= cutoff) return false;
                // Forbid other readers and writers while allowing the owner's delete to go through on Windows.
                using (var handle = File.Open(file.FullName, FileMode.Open, FileAccess.Read, FileShare.Delete))
                {
                    file.Refresh();
                    if (!file.Exists || (file.Attributes & FileAttributes.ReparsePoint) != 0 || file.LastWriteTimeUtc >= cutoff) return false;
                    length = handle.Length;
                    file.Delete();
                    return true;
                }
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }
    }
}
