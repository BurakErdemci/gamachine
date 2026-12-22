using System.Runtime.CompilerServices;
using UnityEngine;

[assembly: InternalsVisibleTo("MCPForUnity.Editor")]
[assembly: InternalsVisibleTo("MCPForUnityTests.EditMode")]

namespace MCPForUnity.Runtime.Playtest
{
    // Incremental rules: a track can be replayed without a scene and its memory does not grow with time.
    internal static class MotionFaults
    {
        internal enum Kind { None, CameraJump, Pop, FrozenSlide, FootSlide, Stuck, Fell, Shaking }

        internal struct Sample
        {
            public int Frame, FrameAdvance;
            public double Time;
            public float Dt;
            public Vector3 Position, Left, Right, TranslationFromSupport;
            public Quaternion Rotation;
            public bool Visible, Cut, Driven;
            public float Floor, BoneMotion;
            public Transform Blocker;
        }

        internal struct Hit
        {
            public Kind Kind;
            public int Frame;
            public double Time;
            public float Severity, A, B;
            public Transform Cause;
            public Vector3 Step;
        }

        internal struct Track
        {
            public Sample Previous;
            public Vector3 LastStep, FrozenTravel, StuckAnchor, Origin;
            public bool Started, EverVisible, HasFeet, FeetSlipping, HasFallen;
            public float LastAngle, LastDistance, Warm, NormalSpeed, NormalTurn, FrozenTime, DrivenTime, DriveLapse;
            public float WalkingTime, SlidingTime, SlidingDistance, LeftLow, RightLow, ContactAge;
            public int LastPlantedFoot, FootChanges, Reversals, FallingFrames;
            public Hit Pending;
            public Vector3 PendingStep, PendingOrigin;
            public Quaternion PendingPose;
        }

        internal static class Limits
        {
            // Wait for a baseline and for objects that were just enabled to settle.
            public const float WarmSeconds = 0.25f;
            public const float BaselineSeconds = 0.25f;
            // A single step must dwarf usual motion and occupy a meaningful fraction of the subject.
            public const float CameraStepInSizes = 0.22f;
            public const float CameraAngleDegrees = 10f;
            public const float CameraRatio = 4f;
            public const float BodyStepInSizes = 0.8f;
            public const float BodyRatio = 6f;
            // The next frame must be quiet, with most of the displacement retained.
            public const float QuietRatio = 0.35f;
            public const float RetainedRatio = 0.7f;
            public const float CameraRetainedSeconds = 0.15f; // Short impact kicks return without changing the shot.
            public const float UnexplainedRelocationRank = 2.8f;
            public const float ObstructedCameraRank = 8f;
            public const float ReturnInSizes = 0.1f; // The destination matches a position already visited.
            // Avoid mistaking sparse input pulses for an idle actor between commands.
            public const float DriveGraceSeconds = 0.18f;
            // One second of visible, bone-still translation is unlikely to be an idle blend or blink.
            public const float FrozenSeconds = 1f;
            public const float FrozenSpeedInSizes = 0.16f;
            public const float BoneSpeedInSizes = 0.055f;
            // Only repeatedly planted low feet during a walk can be evaluated confidently.
            public const float WalkSpeedInSizes = 0.25f;
            public const float FootClearanceInSizes = 0.045f;
            public const float FootGroundSpeedInSizes = 0.25f;
            public const float FootSpeedAgainstRoot = 0.45f;
            public const float MinFootContactSeconds = 0.065f;
            public const float MinWalkingSeconds = 1.4f;
            public const float MinSlidingShare = 0.22f;
            public const int MinFootChanges = 3;
            // A drive request can briefly lapse between strides; the displacement limit is in meters.
            public const float StuckSeconds = 3f;
            public const float StuckRadius = 0.2f;
            public const float StuckRadiusInSizes = 0.12f; // Leave room for small characters to visibly advance.
            // Require a drop below the lowest drawn world plus clearance, and persistent descent.
            public const float FallClearanceInSizes = 2f;
            public const int FallFrames = 4;
            // Several strong reversals separate chatter from a bounce or a quick turn.
            public const float ShakeStepInSizes = 0.045f;
            public const float ShakeDot = -0.8f;
            public const int ShakeReversals = 7;
        }

        internal static bool Finite(Vector3 p) =>
            Finite(p.x) && Finite(p.y) && Finite(p.z);

        private static bool Finite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        private static bool Continuous(in Track state, in Sample pose) =>
            state.Started && pose.Frame == state.Previous.Frame + System.Math.Max(1, pose.FrameAdvance) && pose.Dt > 0 && !pose.Cut;

        private static Hit At(Kind kind, in Sample pose, float severity, float a, float b = 0) =>
            new Hit { Kind = kind, Frame = pose.Frame, Time = pose.Time, Severity = severity, A = a, B = b };

        internal static Hit Camera(ref Track state, in Sample pose, float size)
        {
            if (!Finite(pose.Position)) return default;
            if (!Continuous(state, pose))
            {
                state = new Track { Started = true, Previous = pose };
                return default;
            }
            Vector3 step = pose.Position - state.Previous.Position;
            float distance = step.magnitude;
            float angle = Quaternion.Angle(pose.Rotation, state.Previous.Rotation);
            Hit hit = default;
            bool returned = false;
            if (state.Pending.Kind != Kind.None)
            {
                float moved = state.PendingStep.magnitude;
                Vector3 fromBefore = pose.Position - state.PendingOrigin;
                bool quiet = distance <= Mathf.Max(moved * Limits.QuietRatio, size * 0.035f)
                    && angle <= Mathf.Max(state.Pending.B * Limits.QuietRatio, 2f);
                bool retained = Vector3.Dot(state.PendingStep, fromBefore) >= moved * moved * Limits.RetainedRatio
                    && Quaternion.Angle(state.PendingPose, pose.Rotation) >= state.Pending.B * Limits.RetainedRatio;
                if (!quiet || !retained)
                {
                    returned = !retained;
                    state.Pending = default;
                }
                else if (pose.Time - state.Pending.Time >= Limits.CameraRetainedSeconds)
                {
                    hit = state.Pending;
                    state.Pending = default;
                }
            }
            float distanceLimit = Mathf.Max(size * Limits.CameraStepInSizes, Limits.CameraRatio * state.NormalSpeed * pose.Dt);
            float angleLimit = Mathf.Max(Limits.CameraAngleDegrees, Limits.CameraRatio * state.NormalTurn * pose.Dt);
            float ratio = Mathf.Max(distance / distanceLimit, angle / angleLimit);
            if (!returned && state.Pending.Kind == Kind.None && state.Warm >= Limits.WarmSeconds && ratio > 1
                && state.LastStep.magnitude < Mathf.Max(distanceLimit, distance * Limits.QuietRatio)
                && state.LastAngle < Mathf.Max(angleLimit, angle * Limits.QuietRatio))
            {
                state.Pending = At(Kind.CameraJump, pose, Limits.UnexplainedRelocationRank, distance, angle);
                state.Pending.Cause = pose.Blocker != null ? pose.Blocker : state.Previous.Blocker;
                if (state.Pending.Cause != null) state.Pending.Severity = Limits.ObstructedCameraRank + ratio;
                state.PendingStep = step;
                state.PendingOrigin = state.Previous.Position;
                state.PendingPose = state.Previous.Rotation;
            }
            float blend = Mathf.Min(1, pose.Dt / Limits.BaselineSeconds);
            state.NormalSpeed = Mathf.Lerp(state.NormalSpeed, Mathf.Min(distance, distanceLimit) / pose.Dt, blend);
            state.NormalTurn = Mathf.Lerp(state.NormalTurn, Mathf.Min(angle, angleLimit) / pose.Dt, blend);
            state.LastStep = step;
            state.LastAngle = angle;
            state.Warm += pose.Dt;
            state.Previous = pose;
            return hit;
        }

        internal static Hit Body(ref Track state, in Sample pose, float size, bool canPop, bool actor)
        {
            if (!Finite(pose.Position))
            {
                if ((!actor && !state.EverVisible) || state.HasFallen) return default;
                state.HasFallen = true;
                state.Started = false;
                return At(Kind.Fell, pose, 20, float.NaN);
            }
            if (!Continuous(state, pose))
            {
                state = new Track { Started = true, Previous = pose, Origin = pose.Position, EverVisible = pose.Visible };
                return default;
            }
            state.EverVisible |= pose.Visible;
            Vector3 step = pose.Position - state.Previous.Position - pose.TranslationFromSupport;
            float distance = step.magnitude;
            float blend = Mathf.Min(1, pose.Dt / Limits.BaselineSeconds);
            if (distance == 0 && state.Pending.Kind == Kind.None)
            {
                state.Previous = pose;
                RefreshStationary(ref state, pose.Frame, pose.Time, pose.Dt, blend);
                if (pose.Position.y >= pose.Floor) state.HasFallen = false;
                return default;
            }
            float limit = Mathf.Max(size * Limits.BodyStepInSizes, state.NormalSpeed * pose.Dt * Limits.BodyRatio);
            Hit hit = default;
            if (state.Pending.Kind != Kind.None && pose.Visible && distance < state.Pending.A * Limits.QuietRatio)
                hit = state.Pending;
            state.Pending = default;
            if (canPop && pose.Visible && state.Previous.Visible && state.Warm >= Limits.WarmSeconds
                && distance > limit && state.LastDistance < distance * Limits.QuietRatio
                && (actor || !NearPreviousPosition(pose.Position, state.Origin, size)))
            {
                state.Pending = At(Kind.Pop, pose, Limits.UnexplainedRelocationRank, distance, limit);
                state.Pending.Step = step;
            }

            state.FallingFrames = step.y < -size * pose.Dt * 0.3f ? state.FallingFrames + 1 : 0;
            float drop = pose.Floor - pose.Position.y;
            if (!state.HasFallen && (actor || state.EverVisible) && state.FallingFrames >= Limits.FallFrames
                && drop > size * Limits.FallClearanceInSizes)
            {
                hit = At(Kind.Fell, pose, 12 + drop / size, drop);
                state.HasFallen = true;
            }
            if (drop < 0) state.HasFallen = false;

            float previous = state.LastDistance;
            if (pose.Visible && state.Previous.Visible && distance >= size * Limits.ShakeStepInSizes
                && previous >= size * Limits.ShakeStepInSizes && distance < previous * 2.5f
                && previous < distance * 2.5f && Vector3.Dot(step, state.LastStep) < Limits.ShakeDot * distance * previous)
                state.Reversals++;
            else
                state.Reversals = 0;
            if (state.Reversals == Limits.ShakeReversals && hit.Kind == Kind.None)
                hit = At(Kind.Shaking, pose, 2 + distance / size, distance, Limits.ShakeReversals);

            state.Previous = pose;
            state.LastStep = step;
            state.LastDistance = distance;
            state.Warm += pose.Dt;
            state.NormalSpeed = Mathf.Lerp(state.NormalSpeed, Mathf.Min(distance, limit) / pose.Dt, blend);
            return hit;
        }

        internal static void RefreshStationary(ref Track state, int frame, double time, float dt, float blend)
        {
            state.Previous.Frame = frame;
            state.Previous.Time = time;
            state.Previous.Dt = dt;
            state.Warm += dt;
            state.LastStep = Vector3.zero;
            state.LastDistance = 0;
            state.Reversals = state.FallingFrames = 0;
            state.NormalSpeed *= 1 - blend;
        }

        internal static Hit Frozen(ref Track state, in Sample pose, float size, bool hasBones)
        {
            Hit hit = default;
            Vector3 step = pose.Position - state.Previous.Position - pose.TranslationFromSupport;
            float distance = step.magnitude;
            bool sliding = hasBones && Continuous(state, pose) && pose.Visible && state.Previous.Visible
                && pose.BoneMotion <= size * Limits.BoneSpeedInSizes * pose.Dt
                && distance >= size * Limits.FrozenSpeedInSizes * pose.Dt
                && distance <= size * Limits.BodyStepInSizes;
            if (sliding)
            {
                float prior = state.FrozenTime;
                state.FrozenTime += pose.Dt;
                state.FrozenTravel += step;
                if (state.FrozenTime >= Limits.FrozenSeconds)
                {
                    float speed = state.FrozenTravel.magnitude / state.FrozenTime;
                    if (speed >= size * Limits.FrozenSpeedInSizes && prior < Limits.FrozenSeconds)
                        hit = At(Kind.FrozenSlide, pose, 3 + speed / size, speed, state.FrozenTime);
                }
            }
            else
            {
                state.FrozenTime = 0;
                state.FrozenTravel = Vector3.zero;
            }
            state.Started = Finite(pose.Position);
            state.Previous = pose;
            return hit;
        }

        internal static Hit Feet(ref Track state, in Sample pose, float size, bool hasFeet)
        {
            if (!hasFeet || !pose.Visible || !Finite(pose.Position) || !Finite(pose.Left) || !Finite(pose.Right))
            {
                state = default;
                return default;
            }

            float left = pose.Left.y - pose.Position.y;
            float right = pose.Right.y - pose.Position.y;
            Hit hit = default;
            if (Continuous(state, pose))
            {
                // The low envelope rises slowly as a character climbs and falls immediately on contact.
                state.LeftLow = Mathf.Min(left, state.LeftLow + size * pose.Dt * 0.04f);
                state.RightLow = Mathf.Min(right, state.RightLow + size * pose.Dt * 0.04f);
                float rootSpeed = Horizontal(pose.Position - state.Previous.Position - pose.TranslationFromSupport) / pose.Dt;
                if (rootSpeed >= size * Limits.WalkSpeedInSizes && rootSpeed < size * 3.5f)
                {
                    state.WalkingTime += pose.Dt;
                    bool leftFoot = left < right;
                    int foot = leftFoot ? 1 : 2;
                    float clearance = leftFoot ? left - state.LeftLow : right - state.RightLow;
                    float separation = Mathf.Abs(left - right);
                    if (clearance < size * Limits.FootClearanceInSizes && separation > size * Limits.FootClearanceInSizes)
                    {
                        if (state.LastPlantedFoot != foot)
                        {
                            if (state.LastPlantedFoot != 0) state.FootChanges++;
                            state.LastPlantedFoot = foot;
                            state.ContactAge = 0;
                        }
                        state.ContactAge += pose.Dt;
                        Vector3 delta = (leftFoot ? pose.Left - state.Previous.Left : pose.Right - state.Previous.Right)
                            - pose.TranslationFromSupport;
                        float speed = Horizontal(delta) / pose.Dt;
                        if (state.ContactAge >= Limits.MinFootContactSeconds
                            && Mathf.Abs(delta.y) < size * 0.3f * pose.Dt
                            && speed > Mathf.Max(size * Limits.FootGroundSpeedInSizes, rootSpeed * Limits.FootSpeedAgainstRoot))
                        {
                            state.SlidingTime += pose.Dt;
                            state.SlidingDistance += speed * pose.Dt;
                        }
                    }
                    else state.ContactAge = 0;
                }
                float share = state.WalkingTime > 0 ? state.SlidingTime / state.WalkingTime : 0;
                if (state.WalkingTime >= Limits.MinWalkingSeconds && state.FootChanges >= Limits.MinFootChanges
                    && share >= Limits.MinSlidingShare && !state.FeetSlipping)
                {
                    state.FeetSlipping = true;
                    hit = At(Kind.FootSlide, pose, 3 + share * 3, share, state.SlidingDistance / state.SlidingTime);
                }
            }
            else
            {
                state = new Track { Started = true, LeftLow = left, RightLow = right };
            }
            state.Previous = pose;
            return hit;
        }

        private static float Horizontal(Vector3 delta) => Mathf.Sqrt(delta.x * delta.x + delta.z * delta.z);

        internal static bool NearPreviousPosition(Vector3 current, Vector3 previous, float size)
        {
            float radius = size * Limits.ReturnInSizes;
            return (current - previous).sqrMagnitude <= radius * radius;
        }

        internal static Hit Stuck(ref Track state, in Sample pose, float size = 1.8f)
        {
            if (!Finite(pose.Position))
            {
                state = default;
                return default;
            }
            state.DriveLapse = pose.Driven ? 0 : state.DriveLapse + pose.Dt;
            bool driven = pose.Driven || (state.DrivenTime > 0 && state.DriveLapse <= Limits.DriveGraceSeconds);
            float radius = Mathf.Min(Limits.StuckRadius, size * Limits.StuckRadiusInSizes);
            if (!Continuous(state, pose) || !driven
                || (pose.Position - state.StuckAnchor).sqrMagnitude > radius * radius)
            {
                state.StuckAnchor = pose.Position;
                state.DrivenTime = 0;
            }
            float prior = state.DrivenTime;
            if (driven) state.DrivenTime += pose.Dt;
            state.Started = true;
            state.Previous = pose;
            return prior < Limits.StuckSeconds && state.DrivenTime >= Limits.StuckSeconds
                ? At(Kind.Stuck, pose, 7, state.DrivenTime, radius) : default;
        }
    }
}
