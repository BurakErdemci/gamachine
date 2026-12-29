using System.Linq;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MCPForUnity.Editor.Helpers
{
    internal static class BridgeResponse
    {
        internal static string Serialize(object response, string command = null)
        {
            // A handler may return a shared JObject, such as a retained job snapshot.
            var token = response is JToken existing ? existing.DeepClone() : JToken.FromObject(response);
            if (token is JObject body) Normalize(body, command);
            return token.ToString(Formatting.None);
        }

        private static string Text(JToken value) =>
            value?.Type == JTokenType.String && !string.IsNullOrWhiteSpace(value.Value<string>())
                ? value.Value<string>() : null;

        private static void Normalize(JObject body, string command)
        {
            command = Text(body["tool"]) ?? Text(body["command"]) ?? command;
            var result = body["result"] as JObject;
            if (result != null) Normalize(result, command);

            if (command == "batch_execute" && body["data"] is JObject data && data["results"] is JArray rows)
            {
                foreach (var row in rows.OfType<JObject>()) Normalize(row, command);
            }

            string status = Text(body["status"]);
            bool failed = body["success"]?.Type == JTokenType.Boolean && !body.Value<bool>("success");
            bool failedRow = body["callSucceeded"]?.Type == JTokenType.Boolean && !body.Value<bool>("callSucceeded");
            if (!failed && !failedRow && status != "error" && Text(body["_mcp_status"]) != "error") return;

            string detail = Text(body["code"]) ?? Text(body["state"]) ?? Text((body["data"] as JObject)?["state"]) ?? status;
            string suffix = detail == null ? "" : $" ({detail})";
            body["message"] = Text(body["message"]) ?? Text(body["error"]) ?? Text(result?["message"])
                ?? $"{command ?? "Unity command"} failed without a reason{suffix}.";
        }
    }

    public interface IMcpResponse
    {
        [JsonProperty("success")]
        bool Success { get; }
    }

    public sealed class SuccessResponse : IMcpResponse
    {
        [JsonProperty("success")]
        public bool Success => true;

        [JsonIgnore]
        public bool success => Success; // Backward-compatible casing for reflection-based tests

        [JsonProperty("message")]
        public string Message { get; }

        [JsonProperty("data", NullValueHandling = NullValueHandling.Ignore)]
        public object Data { get; }

        [JsonIgnore]
        public object data => Data;

        public SuccessResponse(string message, object data = null)
        {
            Message = message;
            Data = data;
        }
    }

    public sealed class ErrorResponse : IMcpResponse
    {
        [JsonProperty("success")]
        public bool Success => false;

        [JsonIgnore]
        public bool success => Success; // Backward-compatible casing for reflection-based tests

        [JsonProperty("code", NullValueHandling = NullValueHandling.Ignore)]
        public string Code { get; }

        [JsonIgnore]
        public string code => Code;

        [JsonProperty("error")]
        public string Error { get; }

        [JsonIgnore]
        public string error => Error;

        [JsonProperty("message", NullValueHandling = NullValueHandling.Ignore)]
        public string Message { get; }

        [JsonIgnore]
        public string message => Message;

        [JsonProperty("data", NullValueHandling = NullValueHandling.Ignore)]
        public object Data { get; }

        [JsonIgnore]
        public object data => Data;

        public ErrorResponse(string messageOrCode, object data = null)
        {
            Code = messageOrCode;
            Error = messageOrCode;
            Data = data;
        }

        /// <summary>A stable error token plus a human sentence, the shape the Python server's MCPResponse uses.</summary>
        public ErrorResponse(string code, string message, object data)
        {
            Code = code;
            Error = code;
            Message = message;
            Data = data;
        }
    }

    public sealed class PendingResponse : IMcpResponse
    {
        [JsonProperty("success")]
        public bool Success => true;

        [JsonIgnore]
        public bool success => Success; // Backward-compatible casing for reflection-based tests

        [JsonProperty("_mcp_status")]
        public string Status => "pending";

        [JsonIgnore]
        public string _mcp_status => Status;

        [JsonProperty("_mcp_poll_interval")]
        public double PollIntervalSeconds { get; }

        [JsonIgnore]
        public double _mcp_poll_interval => PollIntervalSeconds;

        [JsonProperty("message", NullValueHandling = NullValueHandling.Ignore)]
        public string Message { get; }

        [JsonIgnore]
        public string message => Message;

        [JsonProperty("data", NullValueHandling = NullValueHandling.Ignore)]
        public object Data { get; }

        [JsonIgnore]
        public object data => Data;

        public PendingResponse(string message = "", double pollIntervalSeconds = 1.0, object data = null)
        {
            Message = string.IsNullOrEmpty(message) ? null : message;
            PollIntervalSeconds = pollIntervalSeconds;
            Data = data;
        }
    }
}
