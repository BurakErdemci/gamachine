using UnityEngine;

/// <summary>Brings another component by itself, the way many project scripts do in Reset.</summary>
public sealed class AddsColliderInReset : MonoBehaviour
{
    private void Reset()
    {
        if (!GetComponent<SphereCollider>()) gameObject.AddComponent<SphereCollider>();
    }
}
