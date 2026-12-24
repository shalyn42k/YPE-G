"""Сторож чисел (step 4, piece 1): числовые константы уровня модуля в app/, core/, plugins/ записаны в tests/data/numbers.json.

Меняешь число или заводишь новое — сначала запиши его в файл: ради этого и тест, число не меняется незаметно.
Не проверяется: числа внутри функций (`max_tokens=500`, `[:200]`) — их найдёт опись 0.5.7."""
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).parent / "data" / "numbers.json"


def _num(node):
    """Число, кортеж/список/множество чисел или None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and (v := _num(node.operand)) is not None and not isinstance(v, list):
        return -v
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and node.elts:
        vals = [_num(e) for e in node.elts]
        if all(v is not None and not isinstance(v, list) for v in vals):
            return vals
    return None


def scan(root: Path = ROOT) -> dict[str, object]:
    out: dict[str, object] = {}
    for top in ("app", "core", "plugins"):
        for p in sorted((root / top).rglob("*.py")):
            for n in ast.parse(p.read_text(encoding="utf-8")).body:
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign) and n.value is not None:
                    targets, value = [n.target], n.value
                else:
                    continue
                v = _num(value)
                for t in targets:
                    if v is not None and isinstance(t, ast.Name) and t.id.isupper():
                        out[f"{p.relative_to(root).as_posix()}:{t.id}"] = v
    return out


def test_module_level_numbers_match_the_list():
    want = json.loads(DATA.read_text(encoding="utf-8"))
    got = scan()
    new = {k: v for k, v in got.items() if k not in want}
    gone = sorted(k for k in want if k not in got)
    changed = {k: (want[k], got[k]) for k in got if k in want and want[k] != got[k]}
    assert not (new or gone or changed), f"tests/data/numbers.json is out of date: new {new}, gone {gone}, changed {changed}"


def test_the_scan_sees_known_numbers():
    got = scan()
    assert got["core/chat/timeline.py:NIGHT_GAP_H"] == 4


def test_the_scan_catches_a_new_number(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "core").mkdir()
    (tmp_path / "plugins").mkdir()
    (tmp_path / "app" / "x.py").write_text("LIMIT = 5\nNAME = 'a'\nlow = 3\nPAIR = (1, 2)\nNEG: int = -1\ndef f():\n    INNER = 9\n")
    assert scan(tmp_path) == {"app/x.py:LIMIT": 5, "app/x.py:PAIR": [1, 2], "app/x.py:NEG": -1}
