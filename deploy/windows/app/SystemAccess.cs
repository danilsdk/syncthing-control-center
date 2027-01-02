using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Text;
using System.Web.Script.Serialization;

namespace SCC {
    internal sealed class Snapshot {
        internal readonly string Stage, Role, Operation;
        internal Snapshot(string stage, string role, string operation) {
            Stage = stage; Role = role; Operation = operation;
        }
        internal bool ReadyOwner { get { return Role == "center" && Stage == "ready"; } }
        internal bool CanChange {
            get {
                if (Operation != null) return false;
                return ReadyOwner || Stage == "choose" || Stage == "retired" ||
                    (Role == "center" && (Stage == "source" || Stage == "owner" || Stage == "failed" || Stage == "retired")) ||
                    (Role == "device" && (Stage == "invitation" || Stage == "paired" || Stage == "source" ||
                                           Stage == "device" || Stage == "verify" || Stage == "failed"));
            }
        }
        internal string Caption {
            get {
                if (Operation != null) {
                    switch (Operation) {
                        case "recovering": return "Идёт восстановление";
                        case "updating": return "Устанавливается обновление";
                        case "transferring": return "Идёт перенос центра";
                        case "removing": return "Идёт удаление";
                        default: return "Состояние операции неизвестно";
                    }
                }
                if (ReadyOwner) return "Центр запущен";
                if (Stage == "failed") return "Нужна проверка запуска";
                if (Stage == "retired") return "Управление передано";
                if (Stage == "paired") return "Служба устройства запущена";
                if (Stage == "unknown") return "Нет свежего состояния";
                return CanChange ? "Ожидается настройка" : "Идёт запуск";
            }
        }
    }

    // Only named methods can issue authenticated loopback calls. No URI from content.
    internal sealed partial class Channel {
        internal Snapshot ReadStatus() {
            var fields = Parse(Send("status", null, null), 5);
            Require((string)fields["notification_owner"] == "core");
            return new Snapshot((string)fields["stage"], (string)fields["role"], (string)fields["operation"]);
        }

        internal void CheckGeneration() {
            var current = new Channel(Program.Home);
            Array.Clear(current.key, 0, current.key.Length);
            Require(Profile == current.Profile && Generation == current.Generation && Origin == current.Origin);
        }

        Dictionary<string,object> Request(string path, string session, string csrf) {
            var request = (HttpWebRequest)WebRequest.Create(Origin + path);
            bool stop = path == "/setup/stop";
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.KeepAlive = false;
            request.Timeout = request.ReadWriteTimeout = 4000;
            request.MaximumResponseHeadersLength = 8;
            request.CookieContainer = new CookieContainer();
            request.CookieContainer.Add(request.RequestUri, new Cookie("scc_window", Cookie, "/"));
            if (session != null) request.CookieContainer.Add(request.RequestUri, new Cookie("scc_session", session, "/"));
            if (path.StartsWith("/setup/", StringComparison.Ordinal)) request.Headers["X-SCC-Setup"] = "desktop-v1";
            if (stop) {
                request.Method = "POST";
                request.ContentLength = 0;
                request.Headers["Origin"] = Origin;
                if (csrf != null) request.Headers["X-CSRF-Token"] = csrf;
            }
            using (var response = (HttpWebResponse)request.GetResponse()) {
                Require((int)response.StatusCode == (stop ? 204 : 200));
                if (stop) return null;
                if (path == "/api/auth/me") Require(response.Headers["X-SCC-Desktop"] == "1");
                using (var stream = response.GetResponseStream())
                using (var buffer = new MemoryStream()) {
                    byte[] block = new byte[2048];
                    int count;
                    while ((count = stream.Read(block, 0, block.Length)) > 0) {
                        Require(buffer.Length + count <= 65536);
                        buffer.Write(block, 0, count);
                    }
                    var json = new JavaScriptSerializer { MaxJsonLength = 65536, RecursionLimit = 12 };
                    return json.Deserialize<Dictionary<string,object>>(
                        new UTF8Encoding(false, true).GetString(buffer.ToArray()));
                }
            }
        }

        internal string Authorize(Snapshot expected, string session) {
            CheckGeneration();
            var state = ReadStatus();
            Require(expected.CanChange && state.CanChange && expected.Role == state.Role && expected.Stage == state.Stage);
            if (!state.ReadyOwner) return null;
            Require(!String.IsNullOrEmpty(session));
            var me = Request("/api/auth/me", session, null);
            var user = (Dictionary<string,object>)me["user"];
            Guid id;
            Require(Guid.TryParseExact((string)user["id"], "D", out id));
            // The Session DTO omits the administrator default. Confirm it independently
            // against the server's owner-only maintenance route.
            Require(!user.ContainsKey("role") || (string)user["role"] == "administrator");
            Request("/setup/maintenance", session, null);
            Require(!String.IsNullOrEmpty((string)me["csrf_token"]));
            return (string)me["csrf_token"];
        }

        internal void Stop(Snapshot expected, string session) {
            string token = Authorize(expected, session);
            Request("/setup/stop", session, token);
        }

        internal string Invitation() {
            CheckGeneration();
            var local = Request("/setup/state", null, null);
            if ((string)local["stage"] != "paired" || (string)local["link"] != "online") return null;
            var summary = local["device_summary"] as Dictionary<string,object>;
            if (summary == null || !Object.Equals(summary["fresh"], true)) return null;
            var request = Request("/setup/share/status", null, null);
            // The core validates the live device, folder binding and window before
            // exposing a direct request. Only retain its public id, never the choice.
            object value;
            if (request.TryGetValue("direct", out value) && value != null) {
                var file = (Dictionary<string,object>)value;
                if ((string)file["phase"] == "requested")
                    return "file:" + Guid.ParseExact((string)file["id"], "N").ToString("N");
            }
            if ((string)request["phase"] != "offered" || (int)request["expires"] < 1) return null;
            return "folder:" + Guid.Parse((string)request["operation"]).ToString("D");
        }
    }
}
