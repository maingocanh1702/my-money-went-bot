"""Guard: /lang en must not leak Vietnamese, and every t()/_tr() key must exist."""
import ast
import pathlib
import re

from i18n.en import STRINGS as EN
from i18n.vi import STRINGS as VI

ROOT = pathlib.Path(__file__).resolve().parents[2]
VI_CHARS = re.compile(
    r"[àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ]",
    re.I,
)
# Language-name labels are intentionally shown in their own language.
ALLOWED_VI_IN_EN = {"lang.title"}  # bilingual heading
# "0đ" is the currency suffix used by fmt_amount in every language.
CURRENCY = re.compile(r"(?<=\d)đ")


def _has_vi(text: str) -> bool:
    return bool(VI_CHARS.search(CURRENCY.sub("", text)))


def test_english_strings_have_no_vietnamese():
    leaks = [
        k for k, v in EN.items()
        if k not in ALLOWED_VI_IN_EN and _has_vi(v)
    ]
    assert not leaks, f"Vietnamese text in EN strings: {leaks[:15]}"


def test_english_not_identical_to_vietnamese_for_extracted_keys():
    # An EN value equal to its VI value (with diacritics) means a missed translation.
    same = [k for k in EN if k in VI and EN[k] == VI[k] and _has_vi(VI[k])]
    assert not same, same[:15]


def _referenced_keys():
    keys = set()
    skip = {"tests", ".venv", "venv", "scripts", "i18n"}
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in skip:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in {"t", "_tr"}
                and n.args
                and isinstance(n.args[0], ast.Constant)
                and isinstance(n.args[0].value, str)
            ):
                keys.add(n.args[0].value)
    return keys


def test_every_referenced_key_exists_in_both_languages():
    refs = _referenced_keys()
    assert refs, "expected to find t()/_tr() calls"
    missing_vi = sorted(k for k in refs if k not in VI)
    missing_en = sorted(k for k in refs if k not in EN)
    assert not missing_vi, missing_vi[:15]
    assert not missing_en, missing_en[:15]
