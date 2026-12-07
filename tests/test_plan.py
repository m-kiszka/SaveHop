import unittest

from savehop.plan import CONFLICT, PULL, PUSH, SAME, make_plan
from savehop.units import UnitInfo


def unit(digest: str, mtime: float = 100.0) -> UnitInfo:
    return UnitInfo(digest, mtime, 1, "file")


class PlanTests(unittest.TestCase):
    def op(self, local, remote, base=None, prefer=None):
        actions = make_plan(
            {"k": local} if local else {},
            {"k": remote} if remote else {},
            {"k": base} if base else {},
            prefer,
        )
        return actions[0].op

    def test_basic_cases(self):
        self.assertEqual(self.op(unit("a"), unit("a")), SAME)
        self.assertEqual(self.op(unit("a"), None), PUSH)
        self.assertEqual(self.op(None, unit("a")), PULL)
        self.assertEqual(self.op(unit("a"), unit("b"), base="a"), PULL)
        self.assertEqual(self.op(unit("a"), unit("b"), base="b"), PUSH)

    def test_conflicts_need_a_preference(self):
        self.assertEqual(self.op(unit("a"), unit("b")), CONFLICT)
        self.assertEqual(self.op(unit("a"), unit("b"), base="c"), CONFLICT)
        self.assertEqual(self.op(unit("a"), unit("b"), prefer="local"), PUSH)
        self.assertEqual(self.op(unit("a"), unit("b"), prefer="remote"), PULL)

    def test_prefer_newer(self):
        self.assertEqual(self.op(unit("a", 200), unit("b", 100), prefer="newer"), PUSH)
        self.assertEqual(self.op(unit("a", 100), unit("b", 200), prefer="newer"), PULL)
        self.assertEqual(self.op(unit("a", 100), unit("b", 101), prefer="newer"), CONFLICT)

    def test_preference_does_not_override_clear_cases(self):
        self.assertEqual(self.op(unit("a", 999), unit("b", 1), base="a", prefer="newer"), PULL)


if __name__ == "__main__":
    unittest.main()
