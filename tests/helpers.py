import csv
import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def project(config: dict, files: dict[str, list[dict]]) -> Path:
    """A temp folder with the given CSVs and config. Returns the config path."""
    tmp = Path(tempfile.mkdtemp(prefix="entityres-test-"))
    for name, rows in files.items():
        write_csv(tmp / name, rows)
    path = tmp / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def decide_review(path: Path, decisions: dict[tuple[str, str], str], reviewer="Tester") -> None:
    rows = read_csv(path)
    for r in rows:
        d = decisions.get((r["a_id"], r["b_id"]), "")
        r["decision"], r["reviewer"] = d, reviewer if d else ""
    if rows:
        write_csv(path, rows)
