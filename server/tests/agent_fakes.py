"""Hand-made frames and a scripted LLM, for testing the SQL assistant without a model."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.frame import LIST_FIELDS, Frame, LLMFrame, Said  # noqa: E402


def F(**kw):
    """A hand-made CHECKED frame."""
    for f in LIST_FIELDS:
        kw.setdefault(f, [])
    kw.setdefault("intent", "data_question")
    return Frame(**kw)


def Q(**kw):
    """A hand-made LLM frame. A value can be (value, quote); otherwise the quote is the value itself
    ('semester N' for semesters)."""
    def said(field, v):
        if isinstance(v, tuple):
            return Said(value=str(v[0]), quote=v[1])
        return Said(value=str(v), quote=f"semester {v}" if field == "semesters" else str(v))
    for f in LIST_FIELDS:
        kw[f] = [said(f, v) for v in kw.get(f, [])]
    for f in ("n", "threshold"):
        if kw.get(f) is not None:
            kw[f] = said(f, kw[f])
    kw.setdefault("intent", "data_question")
    return LLMFrame(**kw)


def run_tests(module_globals):
    """Run every test_* function of a module without pytest (or just those named on the command line);
    exit 1 on any failure."""
    import traceback
    failed = 0
    tests = [(k, v) for k, v in module_globals.items() if k.startswith("test_") and callable(v)
             and (not sys.argv[1:] or k in sys.argv[1:])]
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
