---
title: How do I record gameplay as a video or trailer, with sound?
keywords: video, video kaydı, film, fragman, tanıtım, oynanış, oynanış videosu, kaydet, kayıt, ses, sesli, record, recording, trailer, capture, movie, mp4, ffmpeg, sound, audio, AudioRenderer, silent film, black frames, upside down
covers: play_run, play_session, execute_code
---
No tool records a film, but a play session, one small component and ffmpeg make one with sound, picture by picture.

The tools give stills: play_run keeps up to 8 timed pictures at least a second apart, on a sheet of at most 12, and `play_step(capture=[frames])` gives chosen frames. That is enough to judge a movement, and silent.

## The component (outside Editor folders, compiled before the session starts)
```csharp
#if UNITY_EDITOR
using System.Collections; using System.IO; using Unity.Collections; using UnityEngine;
public sealed class Film : MonoBehaviour {
    static Film take; string folder; FileStream sound; int seen, pictures; float peak;
    public static string Begin(string folder) {
        if (!Application.isPlaying || take || Directory.Exists(folder) || AudioSettings.speakerMode != AudioSpeakerMode.Stereo)
            return "Needs play mode, no other take, a new folder and stereo.";
        UnityEditor.PlayModeWindow.SetCustomRenderingResolution(1920, 1080, "Film");
        if (!AudioRenderer.Start()) return "AudioRenderer did not start.";
        take = new GameObject("Film").AddComponent<Film>(); DontDestroyOnLoad(take.gameObject);
        Directory.CreateDirectory(take.folder = folder); take.sound = File.Create(folder + "/sound.raw");
        return AudioSettings.outputSampleRate + " Hz";
    }
    public static string End() {
        string report = take ? $"{take.pictures} pictures, sound peak {take.peak:F3}" : "Not recording.";
        if (take) DestroyImmediate(take.gameObject);
        return report;
    }
    void OnDestroy() { AudioRenderer.Stop(); sound?.Dispose(); }
    IEnumerator Start() {
        for (var end = new WaitForEndOfFrame(); ;) {
            yield return end;
            using var heard = new NativeArray<float>(AudioRenderer.GetSampleCountForCaptureFrame() * 2, Allocator.Temp);
            AudioRenderer.Render(heard);  // every frame, also the two skipped while the size changes
            if (seen++ < 2) continue;
            foreach (float s in heard) peak = Mathf.Max(peak, Mathf.Abs(s)); sound.Write(heard.Reinterpret<byte>(4).ToArray());
            var picture = ScreenCapture.CaptureScreenshotAsTexture();
            File.WriteAllBytes($"{folder}/{pictures++:D5}.jpg", picture.EncodeToJPG(95)); Destroy(picture);
        }
    }
}
#endif
```

## One take
1. `play_session start`. Its fixed step (1/60 s) keeps the film even however long a picture takes.
2. execute_code `return Film.Begin("Film/take1");`, then `play_run(action="play_bench", seconds=20)` with your autopilot, and wait. play_bench takes no captures of its own.
3. execute_code `return Film.End();` before you stop the session.
4. In the shell, from the project folder: `ffmpeg -framerate 60 -i Film/take1/%05d.jpg -f f32le -ar 48000 -ac 2 -i Film/take1/sound.raw -vf "scale=out_range=tv,format=yuv420p" -c:v libopenh264 -b:v 16M -c:a aac take1.mp4`. Use the Hz that Begin returned, and delete the pictures when the film is good.
- Try two seconds first. In a Unity 6000.6 editor this component gave 240 pictures and 4.0 s of sound in a 4 s take. Let the game run: frames advanced one by one with `EditorApplication.Step()` gave 0 pictures. A longer recorder made a 67 s film the same way. For a trailer, record short takes and cut them.
- ffmpeg comes with the app but is not on PATH: `resources/Backend/_internal/bin/ffmpeg.exe` in the install folder (Windows: `%LOCALAPPDATA%/Programs/gamachine`). The Windows build has no libx264, and without `-c:v` it quietly writes old MPEG-4. For another build, look at `ffmpeg -encoders`.

## Check the file
- Pictures should be about seconds x 60, sound peak above 0. Record in the editor: in a player build AudioRenderer once gave only zeros.
- `ffmpeg -i take1.mp4 -vf blackdetect=d=0.2 -af volumedetect -f null -`: `max_volume: -91.0 dB` is silence, `black_start` a black stretch.
- `ffmpeg -i take1.mp4 -vf "fps=1,scale=480:-1,tile=4x3" -frames:v 1 sheet.jpg`, then open it: right way up, HUD there, something happening. Raw GPU bytes piped to ffmpeg can come out upside down; saved JPGs avoid that.

Sources: a film recorder an agent wrote for a Unity 6 game (23 Dec 2026) and its two films, PlaytestSession.cs, PlayRunTool.cs, ScreenshotUtility.cs, ffmpeg 8.1.2 as shipped.
