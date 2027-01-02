"""Validate the evidence and print the desktop acceptance matrix without running SCC."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "tests/integration/system/desktop/evidence.json"
TARGETS = ("windows-x64", "macos-arm64")
ROLES = ("center", "device")
# A lab window or extracted image is never counted as an installed application.
KINDS = {"core-manifest", "portable", "installer-image", "installed-vm", "installed-client"}
CASES = {
    "offline": "Установка без сети и среды разработки",
    "registration": "Регистрация и запуск с иконки",
    "startup": "Включение и отключение после входа в ОС",
    "first-run": "Выбор роли и повторное открытие",
    "pre-owner": "Прерывание до создания владельца",
    "local-session": "Занятый порт и отказ чтения сеанса",
    "port": "Возврат после изменения порта",
    "external": "Стандартный путь, работающая и остановленная внешняя служба",
    "profiles": "Выбор профиля и сохранность идентичности",
    "refusal": "Отказ прав, несовместимая версия и отсутствие источника",
    "pair": "Сопряжение, подтверждение и отзыв",
    "share": "Запрос папки и отказ от устаревшего согласия",
    "copy": "Подтверждённая копия и проверка изменений",
    "file-transfer": "Разовая передача файла по HTTPS и проверка квитанции",
    "schedule": "Расписание, история и единственный исполнитель",
    "recovery": "Доступ к восстановлению после сбоя БД",
    "restore": "Восстановление из резервной копии",
    "upgrade": "Обновление установленного приложения",
    "rollback": "Принудительный отказ и проверенный возврат",
    "transfer": "Перенос и вход на новом профиле",
    "reinstall": "Удаление средствами SCC и ОС и повторная установка",
    "window": "Окно и активация без браузера, терминала и повторных команд",
    "access": "Доступ владельца и запрет наблюдателю",
    "dialogs": "Системные диалоги, отмена и сверка сохранённого файла",
    "notifications": "Фоновый запрос, показ, отказ и повторное открытие",
    "sleep": "Пробуждение и пересчёт актуального состояния",
    "resources": "Старт, повторное открытие, память и место на диске",
    "distribution": "Источник, хеш, системная подпись и проверка платформой",
}
CENTER = {"pre-owner", "schedule", "recovery", "restore", "transfer", "access"}
STATUS = {"pass": "прошло", "partial": "частично", "fail": "сбой", "untested": "не проверено"}
SOURCE = re.compile(
    r"https://github\.com/danilsdk/syncthing-control-center/"
    r"(?:actions/runs/\d+/job/\d+|blob/[0-9a-f]{40}/docs/agent-log/[ab]/[AB]\d+\.md)"
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def cases(role):
    return [name for name in CASES if name not in CENTER or role == "center"]


def matches_platform(run):
    """Reject explicit OS or CPU contradictions before counting a client result."""
    label = " ".join(run["os"].casefold().split())
    if run["target"] == "windows-x64":
        if run["kind"] == "installed-client" and re.match(r"windows server\b", label):
            return False
        # Intel and AMD can both be x64. Match x86_64 before plain x86.
        label = re.sub(r"\bx86[_-]64\b", "x64", label)
        return label.startswith("windows ") and not re.search(
            r"\b(?:arm(?:64(?:ec)?)?|aarch64|x86|i[3-6]86|apple silicon)\b", label
        )
    return label.startswith("macos ") and not re.search(
        r"\b(?:intel|x86(?:[_-]64)?|amd64|x64|i[3-6]86)\b", label
    )


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate field in evidence")
    return result


def read_report(path):
    report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    require(
        isinstance(report, dict)
        and set(report) == {"version", "runs"}
        and type(report["version"]) is int
        and report["version"] == 1,
        "Unsupported evidence format",
    )
    runs = report["runs"]
    require(isinstance(runs, list) and runs, "No evidence")
    seen = set()
    for run in runs:
        require(
            isinstance(run, dict)
            and set(run)
            == {
                "id",
                "target",
                "os",
                "kind",
                "artifact",
                "sha256",
                "commit",
                "source",
                "results",
            },
            "Unexpected evidence fields",
        )
        key = run["id"]
        require(
            isinstance(key, str) and re.fullmatch(r"[a-z0-9-]{1,48}", key) and key not in seen,
            "Invalid or duplicate run",
        )
        seen.add(key)
        require(run["target"] in TARGETS and run["kind"] in KINDS, "Invalid platform or stage")
        require(
            all(
                isinstance(run[k], str) and re.fullmatch(r"[\w. ()-]{1,96}", run[k])
                for k in ("artifact", "os")
            ),
            "Expected package and OS names without paths",
        )
        require(matches_platform(run), "OS does not match the test target")
        for field, width in (("commit", 40), ("sha256", 64)):
            value = run[field]
            require(
                isinstance(value, str)
                and len(value) == width
                and re.fullmatch(r"[a-f0-9]+", value),
                "Expected a full revision and SHA-256",
            )
        require(
            isinstance(run["source"], str) and SOURCE.fullmatch(run["source"]),
            "Expected a pinned SCC report or job",
        )
        require(
            isinstance(run["results"], dict) and set(run["results"]) == set(ROLES),
            "Specify both roles, using an empty object for untested roles",
        )
        for role, results in run["results"].items():
            require(
                isinstance(results, dict) and set(results) <= set(cases(role)), "Unexpected case"
            )
            require(all(status in STATUS for status in results.values()), "Unexpected status")
    return runs


def rows(run):
    for role, results in run["results"].items():
        for case in cases(role):
            yield role, case, results.get(case, "untested")


def matrix(runs):
    yield "| Прогон | ОС | Цель | Вид | Пакет | Коммит | SHA-256 | Роль | Проверка | Статус |"
    yield "|---|---|---|---|---|---|---|---|---|---|"
    for run in runs:
        for role, case, status in rows(run):
            values = [
                f"[{run['id']}]({run['source']})",
                run["os"],
                run["target"],
                run["kind"],
                run["artifact"],
                run["commit"],
                run["sha256"],
                role,
                CASES[case],
                STATUS[status],
            ]
            yield "| " + " | ".join(values) + " |"


def write_html(target, runs):
    """Emit a standalone report. Only fixed labels and validated evidence leave the index."""
    template = DEFAULT.with_name("report.html").read_text(encoding="utf-8")
    payload = {
        "runs": list(reversed(runs)),
        "cases": {role: [(case, CASES[case]) for case in cases(role)] for role in ROLES},
        "covered": covered(runs),
    }
    # Keep JSON inert in the script data block even if the allowed fields change.
    data = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    require(template.count("__EVIDENCE__") == 1, "Invalid HTML template")
    with target.open("x", encoding="utf-8", newline="\n") as out:
        out.write(template.replace("__EVIDENCE__", data))


def covered(runs):
    # Avoid combining partial reports or comparing different release revisions.
    complete = {target: set() for target in TARGETS}
    for run in runs:
        if run["kind"] == "installed-client" and all(
            status == "pass" for _, _, status in rows(run)
        ):
            complete[run["target"]].add(run["commit"])
    return bool(set.intersection(*complete.values()))


def check_artifact(path, runs):
    require(path.is_file() and not path.is_symlink(), "Expected a regular file")
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    matches = [r["id"] for r in runs if r["sha256"] == checksum and r["artifact"] == path.name]
    require(matches, "Artifact name or SHA-256 does not match the evidence")
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=DEFAULT)
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--html", type=Path, help="Create a new standalone HTML report")
    parser.add_argument("--artifact", type=Path, action="append", default=[])
    parser.add_argument("--require-installed", action="store_true")
    args = parser.parse_args()
    try:
        runs = read_report(args.evidence)
        for path in args.artifact:
            print("Сверены имя и SHA-256 для", ", ".join(check_artifact(path, runs)))
        if args.html:
            write_html(args.html, runs)
    except FileExistsError:
        parser.error("Choose a new report file")
    except (ValueError, OSError, TypeError) as error:
        parser.error(
            str(error) if isinstance(error, ValueError) else "Cannot read evidence or artifact"
        )
    if args.markdown:
        for line in matrix(runs):
            print(line)
    else:
        for run in runs:
            counts = Counter(result for _, _, result in rows(run))
            print(run["id"], ", ".join(f"{label} {counts[key]}" for key, label in STATUS.items()))
    if not covered(runs):
        print("Нет полной проверки установленной версии на двух клиентских ОС.")
        if args.require_installed:
            return 1
    print("Сверка отчёта не подтверждает выпуск. Физическая приёмка #87 ведётся отдельно.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
