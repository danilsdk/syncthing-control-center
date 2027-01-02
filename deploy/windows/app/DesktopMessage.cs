using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text.RegularExpressions;

namespace SCC {
    internal sealed class DesktopMessage {
        internal readonly string Id, Action, Target;
        static readonly Regex Field = new Regex(
            @"\G\s*""(?<key>[a-z]+)""\s*:\s*(?:""(?<word>[a-z0-9_-]+)""|(?<number>[0-9]+))\s*(?<end>[,}])",
            RegexOptions.CultureInvariant);

        DesktopMessage(string id, string action, string target) {
            Id = id; Action = action; Target = target;
        }

        internal static DesktopMessage Read(string raw) {
            // A41 is flat ASCII. Do not normalize duplicate keys or coerce a
            // string version through a general-purpose dictionary deserializer.
            if (String.IsNullOrEmpty(raw) || raw.Length > 384 || raw[0] != '{') return null;
            var fields = new Dictionary<string,string>(StringComparer.Ordinal);
            int i = 1;
            while (true) {
                var m = Field.Match(raw, i);
                if (!m.Success) return null;
                string key = m.Groups["key"].Value;
                if (fields.ContainsKey(key)) return null;
                bool version = key == "v";
                string value = m.Groups[version ? "number" : "word"].Value;
                if (value.Length == 0 || (version && value != "1")) return null;
                fields.Add(key, value);
                i += m.Length;
                if (m.Groups["end"].Value == "}") break;
            }
            if (i != raw.Length || !fields.ContainsKey("v") || !fields.ContainsKey("id") ||
                !Regex.IsMatch(fields["id"], @"\A[a-f0-9]{32}\z") || !fields.ContainsKey("action")) return null;
            if (fields["action"] == "save" && fields.Count == 4 && fields.ContainsKey("purpose") &&
                    fields["purpose"] == "diagnostics")
                return new DesktopMessage(fields["id"], "save", "diagnostics");
            if (fields["action"] == "package" && fields.Count == 5 && fields.ContainsKey("release") &&
                    fields["release"] == "stable" && fields.ContainsKey("platform") &&
                    (fields["platform"] == "windows-x64" || fields["platform"] == "macos-arm64"))
                return new DesktopMessage(fields["id"], "package", fields["platform"]);
            return null;
        }

        static readonly HashSet<string> Problems = new HashSet<string> {
            "Нет локальной сессии. Запустите SCC на компьютере центра и откройте панель из мастера.",
            "Центр ещё не готов. Проверьте запуск в мастере.",
            "Служба обслуживания недоступна. Проверьте базу и службы в мастере.",
            "Нет связи с мастером. Проверьте, запущен ли SCC, и повторите чтение.",
            "Не удалось проверить состояние центра. Повторите чтение."
        };

        // Mirror the fixed report vocabulary. No general 'save arbitrary text' API.
        internal static void ValidateReport(string text) {
            if (String.IsNullOrEmpty(text) || text.Length > 3072) throw new InvalidDataException();
            var parts = text.Split(new string[] {"\n\n"}, StringSplitOptions.None);
            DateTime stamp;
            if (parts.Length != 3 || !DateTime.TryParseExact(parts[0],
                "'Диагностика SCC\nПроверка · 'yyyy-MM-dd'T'HH:mm:ss.fff'Z'",
                CultureInfo.InvariantCulture, DateTimeStyles.None, out stamp)) throw new InvalidDataException();
            var service = parts[1].Split('\n');
            if (service.Length == 2) {
                if (!Problems.Contains(service[0]) || service[1] != "Службы, очередь и копии не проверены.")
                    throw new InvalidDataException();
            } else {
                string[] titles = {"База данных", "Расписания", "Уведомления", "Копия по запросу",
                                    "Копия перед обновлением", "Очередь"};
                if (service.Length != titles.Length) throw new InvalidDataException();
                for (int i = 0; i < service.Length; i++) {
                    string allowed = i < 3 ? "работает|нет ответа" :
                        i < 5 ? "есть|нет|архив недоступен" : "ожидает запуска|пуста";
                    if (!Regex.IsMatch(service[i], @"\A" + titles[i] + " — (" + allowed + @")\z"))
                        throw new InvalidDataException();
                }
            }
            if (parts[2] == "Устройства\nРеестр недоступен") return;
            var nodes = parts[2].Split('\n');
            string[] labels = {"Доступны","Нет связи","Данные устарели","Ошибка проверки","Отключены","Состояние неизвестно"};
            if (nodes.Length != 7 || nodes[0] != "Устройства") throw new InvalidDataException();
            for (int i = 0; i < labels.Length; ++i)
                if (!Regex.IsMatch(nodes[i+1], @"\A" + labels[i] + @" — [0-9]{1,9}\z"))
                    throw new InvalidDataException();
        }
    }
}
