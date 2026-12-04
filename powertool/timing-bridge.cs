using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

internal static class TimingBridge
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 262144, RecursionLimit = 20 };
    static readonly Regex Id = new Regex(@"^[A-Za-z0-9_-]{1,128}$");
    static readonly string[] TokenKeys = {
        "input_token_count", "output_token_count", "cached_token_count", "cache_write_token_count",
        "reasoning_token_count", "tool_token_count", "input_tokens", "output_tokens", "total_tokens"
    };
    static readonly string[] TimingKeys = {
        "ttft_ms", "time_to_first_token_ms", "request_start_ms", "request_started_at_ms",
        "first_output_at_ms", "completed_at_ms", "duration_ms",
        "engine_iapi_ttft_total_ms", "engine_service_ttft_total_ms", "engine_service_total_ms",
        "engine_iapi_tbt_across_engine_calls_ms", "engine_service_tbt_across_engine_calls_ms",
        "responses_duration_excl_engine_and_client_tool_time_ms", "responses_harness_unblocked_ms",
        "responses_pre_inference_ms", "engine_wall_ms", "client_tool_pause_ms", "responses_other_ms",
        "sampling_and_stream_total_ms"
    };

    static object Get(IDictionary<string, object> d, string key)
    {
        object value;
        return d != null && d.TryGetValue(key, out value) ? value : null;
    }
    static IDictionary<string, object> Map(object value) { return value as IDictionary<string, object>; }
    static string Text(IDictionary<string, object> d, string key) { return Get(d, key) as string; }
    static void SelectId(IDictionary<string, object> d, string key, IDictionary<string, object> dest, string name)
    {
        var v = Text(d, key);
        if (v == null || !Id.IsMatch(v)) return;
        object existing;
        if (dest.TryGetValue(name, out existing) && !String.Equals((string)existing, v, StringComparison.Ordinal))
            throw new ArgumentException("Conflicting timing event IDs");
        dest[name] = v;
    }
    static void SelectNumber(IDictionary<string, object> d, string key, IDictionary<string, object> dest)
    {
        var value = Get(d, key);
        if (!(value is int || value is long || value is decimal || value is double || value is string)) return;
        double n;
        if (double.TryParse(Convert.ToString(value, CultureInfo.InvariantCulture), NumberStyles.Float,
                            CultureInfo.InvariantCulture, out n) && n >= 0 && n <= 1e15) dest[key] = n;
    }
    static Dictionary<string, object> Counters(IDictionary<string, object> data, IEnumerable<string> keys)
    {
        var result = new Dictionary<string, object>();
        foreach (var key in keys) SelectNumber(data, key, result);
        return result;
    }
    static IDictionary<string, object> Project(string line)
    {
        if (line.Length > 262144 || !line.StartsWith("{", StringComparison.Ordinal)) return null;
        var info = Json.DeserializeObject(line) as IDictionary<string, object>;
        var target = Text(info, "target");
        var fields = Map(Get(info, "fields"));
        if (fields == null) return null;
        var result = new Dictionary<string, object>();
        SelectId(fields, "thread_id", result, "thread_id");
        SelectId(fields, "conversation.id", result, "thread_id");
        SelectId(fields, "turn_id", result, "turn_id");
        SelectId(fields, "turn.id", result, "turn_id");
        DateTimeOffset stamp;
        if (DateTimeOffset.TryParse(Text(info, "timestamp"), CultureInfo.InvariantCulture,
                                    DateTimeStyles.AssumeUniversal, out stamp))
            result["observed_at"] = stamp.ToUniversalTime().ToString("o");
        if (target == "feedback_tags")
        {
            SelectId(fields, "last_model_response_id", result, "response_id");
            return result.ContainsKey("response_id") ? result : null;
        }
        if (target == "codex_otel.log_only" && Text(fields,"event.name") == "codex.sse_event"
            && Text(fields,"event.kind") == "response.completed")
        {
            var timing = Counters(fields, TimingKeys);
            var tokens = Counters(fields, TokenKeys);
            SelectId(fields, "response_id", result, "response_id");
            if (tokens.Count == 0 && !result.ContainsKey("response_id")) return null;
            result["completion_timing"] = timing;
            result["tokens"] = tokens;
            return result;
        }
        if (target != "codex_api::responses_websocket_timing" || Object.Equals(Get(fields, "warmup"), true)) return null;
        SelectId(fields, "traceparent", result, "traceparent");
        var raw = Text(fields, "payload");
        if (raw == null || raw.Length > 131072) return null;
        var payload = Map(Json.DeserializeObject(raw));
        if (Text(payload,"type") != "responsesapi.websocket_timing") return null;
        // A previous_response_id refers to a different request. Never use it as this row's key.
        SelectId(payload,"response_id",result,"response_id");
        SelectId(Map(Get(payload,"response")),"id",result,"response_id");
        var metrics = Map(Get(payload, "timing_metrics")) ?? payload;
        SelectId(metrics,"response_id",result,"response_id");
        var critical = Map(Get(metrics,"critical_path")) ?? Map(Get(payload,"critical_path"));
        if (critical != null && Text(critical,"scope") == "response")
        {
            SelectId(critical,"response_id",result,"response_id");
            var path = Counters(critical, TimingKeys);
            if (path.Count > 0) result["response_path_timing"] = path;
        }
        var figures = Counters(metrics, TimingKeys);
        // Use only the native client trace field stamped before the send.
        figures.Remove("request_start_ms");
        SelectNumber(fields,"request_start_ms",figures);
        if (figures.Count > 0) result["provider_timing"] = figures;
        return result.ContainsKey("response_id") || figures.Count > 0 || result.ContainsKey("response_path_timing")
            ? result : null;
    }
    static string Quote(string value)
    {
        return "\"" + Regex.Replace(Regex.Replace(value, @"(\\*)""", "$1$1\\\""), @"(\\+)$", "$1$1") + "\"";
    }
    internal const int RowsPerFile = 1200;

    internal static bool ShouldCapture(string control, DateTime now, DateTime deadline, int count)
    {
        if (String.IsNullOrEmpty(control)) return count < RowsPerFile && now <= deadline;
        try { return File.ReadAllText(control) == "on\n"; }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    internal static string CapturePath(string path, int count)
    {
        var part = count / RowsPerFile;
        return part == 0 ? path : Path.Combine(Path.GetDirectoryName(path),
            Path.GetFileNameWithoutExtension(path) + "-" + part.ToString("D3", CultureInfo.InvariantCulture) + ".jsonl");
    }

    // Process-lifetime signals stay writable even if the capture directory is
    // full or inaccessible. Neither signal carries log lines or request data.
    internal sealed class CaptureWriter : IDisposable
    {
        readonly string path;
        EventWaitHandle collected, failed;
        int count;

        internal int Count { get { return count; } }

        internal CaptureWriter(string path, string healthName)
        {
            this.path = path;
            if (healthName == null) return;
            try
            {
                collected = new EventWaitHandle(false, EventResetMode.ManualReset, healthName + ".Collected");
                failed = new EventWaitHandle(false, EventResetMode.ManualReset, healthName + ".Failed");
            }
            catch (UnauthorizedAccessException) { Dispose(); }
            catch (IOException) { Dispose(); }
            catch (Win32Exception) { Dispose(); }
        }

        internal void Append(string projected)
        {
            try
            {
                File.AppendAllText(CapturePath(path, count), projected + "\n", new UTF8Encoding(false));
                ++count;
            }
            catch (IOException) { if (failed != null) failed.Set(); return; }
            catch (UnauthorizedAccessException) { if (failed != null) failed.Set(); return; }
            if (collected != null) collected.Set();
            if (failed != null) failed.Reset();
        }

        public void Dispose()
        {
            if (collected != null) collected.Close();
            if (failed != null) failed.Close();
            collected = failed = null;
        }
    }

    const string TimingPrefix = "GPTPT_TIMING_";
    const string DesktopFamily = "OpenAI.Codex_2p2nqsd0c76g0";
    const int InsufficientBuffer = 122;
    const uint HeadPackages = 0x10;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int FindPackagesByPackageFamily(string family, uint filters, ref uint count,
        IntPtr names, ref uint chars, IntPtr buffer, IntPtr properties);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int GetPackagePathByFullName(string name, ref uint length, StringBuilder path);

    static bool SamePath(string a, string b)
    {
        if (String.IsNullOrEmpty(a) || String.IsNullOrEmpty(b)) return false;
        try
        {
            return String.Equals(
                Path.GetFullPath(a).TrimEnd('\\', '/'),
                Path.GetFullPath(b).TrimEnd('\\', '/'),
                StringComparison.OrdinalIgnoreCase);
        }
        catch (ArgumentException) { return false; }
        catch (NotSupportedException) { return false; }
        catch (PathTooLongException) { return false; }
    }

    // The desktop supplies our bridge as CODEX_CLI_PATH to its tool launchers,
    // but they do not inherit the private environment for app-server timing.
    static string FindRegisteredCli()
    {
        uint count = 0, chars = 0;
        if (FindPackagesByPackageFamily(DesktopFamily, HeadPackages, ref count, IntPtr.Zero,
                ref chars, IntPtr.Zero, IntPtr.Zero) != InsufficientBuffer ||
            count == 0 || count >= 1024 || chars == 0 || chars >= 1048576) return null;

        var names = Marshal.AllocHGlobal(checked((int)count * IntPtr.Size));
        var buffer = Marshal.AllocHGlobal(checked((int)chars * sizeof(char)));
        var properties = Marshal.AllocHGlobal(checked((int)count * sizeof(uint)));
        try
        {
            if (FindPackagesByPackageFamily(DesktopFamily, HeadPackages, ref count, names,
                    ref chars, buffer, properties) != 0) return null;

            string latest = null;
            Version latestVersion = null;
            for (var i = 0; i < count; ++i)
            {
                var name = Marshal.PtrToStringUni(Marshal.ReadIntPtr(names, i * IntPtr.Size));
                var fields = name == null ? new string[0] : name.Split('_');
                Version version;
                if (fields.Length != 5 || !Version.TryParse(fields[1], out version) ||
                    (latestVersion != null && version <= latestVersion)) continue;

                uint length = 0;
                if (GetPackagePathByFullName(name, ref length, null) != InsufficientBuffer ||
                    length == 0 || length > 32768) continue;
                var package = new StringBuilder((int)length);
                if (GetPackagePathByFullName(name, ref length, package) != 0) continue;
                var cli = Path.Combine(package.ToString(), "app", "resources", "codex.exe");
                if (!File.Exists(cli)) continue;
                latest = cli;
                latestVersion = version;
            }
            return latest;
        }
        finally
        {
            Marshal.FreeHGlobal(properties);
            Marshal.FreeHGlobal(buffer);
            Marshal.FreeHGlobal(names);
        }
    }

    static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--projection-stdin")
        {
            for (string line; (line = Console.ReadLine()) != null;)
            {
                try
                {
                    var projected = Project(line);
                    if (projected != null) Console.WriteLine(Json.Serialize(projected));
                }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
            }
            return 0;
        }
        var native = Environment.GetEnvironmentVariable(TimingPrefix + "NATIVE");
        var destination = Environment.GetEnvironmentVariable(TimingPrefix + "CAPTURE");
        var home = Environment.GetEnvironmentVariable("CODEX_HOME");
        var expectedHome = Environment.GetEnvironmentVariable(TimingPrefix + "HOME");
        var control = Environment.GetEnvironmentVariable(TimingPrefix + "CONTROL");
        var dir = Environment.GetEnvironmentVariable(TimingPrefix + "DIR");
        var captureRequested = !String.IsNullOrEmpty(destination);
        var appServer = args.Contains("app-server") && !args.Contains("--help") && captureRequested;
        if (!captureRequested && String.IsNullOrEmpty(native))
        {
            native = FindRegisteredCli();
            if (native == null)
            {
                Console.Error.WriteLine("GPT PowerTool: the registered Codex Desktop CLI is unavailable.");
                return 2;
            }
        }
        if (String.IsNullOrEmpty(native) || !Path.IsPathRooted(native) ||
            !String.Equals(Path.GetFileName(native), "codex.exe", StringComparison.OrdinalIgnoreCase))
            return 2;
        if (captureRequested || !String.IsNullOrEmpty(expectedHome))
        {
            if (!SamePath(home, expectedHome)) return 2;
        }
        // Only write alongside the bound timing directory.
        if (captureRequested &&
            (String.IsNullOrEmpty(dir) ||
             !SamePath(Path.GetDirectoryName(destination), dir) ||
             !Regex.IsMatch(Path.GetFileName(destination), @"^capture-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.jsonl$") ||
             !SamePath(control, Path.Combine(dir, "continuous.enabled"))))
            return 2;
        var info = new ProcessStartInfo(native) {
            Arguments = (appServer ? "-c features.runtime_metrics=true " : "") + String.Join(" ", args.Select(Quote)),
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardError = true
        };
        info.EnvironmentVariables["CODEX_CLI_PATH"] = native;
        info.EnvironmentVariables.Remove(TimingPrefix + "CONTROL");
        info.EnvironmentVariables.Remove(TimingPrefix + "CAPTURE");
        info.EnvironmentVariables.Remove(TimingPrefix + "NATIVE");
        info.EnvironmentVariables.Remove(TimingPrefix + "HOME");
        info.EnvironmentVariables.Remove(TimingPrefix + "DIR");
        if (!appServer)
        {
            using (var passthrough = Process.Start(info))
            {
                passthrough.StandardError.BaseStream.CopyTo(Console.OpenStandardError());
                passthrough.WaitForExit();
                return passthrough.ExitCode;
            }
        }
        info.EnvironmentVariables.Remove("CODEX_ROLLOUT_TRACE_ROOT");
        info.EnvironmentVariables["LOG_FORMAT"] = "json";
        info.EnvironmentVariables["RUST_LOG"] =
            "off,codex_api::responses_websocket_timing=trace,codex_otel.log_only=info,feedback_tags=info";
        // The child inherits stdin/stdout directly. This process consumes stderr
        // only; raw lines are never forwarded and are never written to disk.
        using (var child = Process.Start(info))
        {
            DateTime deadline = DateTime.UtcNow.AddMinutes(15);
            var continuous = !String.IsNullOrEmpty(control);
            var ready = new Dictionary<string, object> { { "capture_started_at", DateTimeOffset.UtcNow.ToString("o") },
                { "app_server_pid", child.Id }, { "app_server_birth", child.StartTime.ToFileTimeUtc() } };
            var statusPath = continuous ? Path.Combine(Path.GetDirectoryName(destination), "continuous-state.json")
                : Path.ChangeExtension(destination, ".state.json");
            try { File.WriteAllText(statusPath, Json.Serialize(ready), new UTF8Encoding(false)); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            var health = continuous ? @"Local\Codex." + TimingPrefix + "Health.v2" : null;
            using (var writer = new CaptureWriter(destination, health))
            {
                for (string line; (line = child.StandardError.ReadLine()) != null;)
                {
                    if (!line.Contains("response.completed") && !line.Contains("responsesapi.websocket_timing")
                        && !line.Contains("last_model_response_id")) continue;
                    if (!ShouldCapture(control, DateTime.UtcNow, deadline, writer.Count)) continue;
                    try
                    {
                        var item = Project(line);
                        if (item != null && ShouldCapture(control, DateTime.UtcNow, deadline, writer.Count))
                            writer.Append(Json.Serialize(item));
                    }
                    catch (ArgumentException) { }
                    catch (InvalidOperationException) { }
                }
            }
            child.WaitForExit();
            return child.ExitCode;
        }
    }
}

