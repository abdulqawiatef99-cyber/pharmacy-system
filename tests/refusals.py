"""What a refusal is, for the tests that ask for one: the program's own words, its code, and not one row of the database different."""


class Refusals:
    """Beside a DBTestCase: `refused` holds the whole database still around a call that must be refused."""
    maxDiff = None

    def everything(self) -> dict:
        names = [r["name"] for r in self.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: sorted(repr(tuple(r)) for r in self.db.all(f'SELECT * FROM "{n}"')) for n in names}

    def refused(self, kind, words: str, call, *, code: str | None = None):
        before = self.everything()
        with self.assertRaises(kind) as e:
            call()
        self.assertEqual(e.exception.message, words)
        if code:
            self.assertEqual(e.exception.code, code)
        after = self.everything()
        self.assertEqual([n for n in before if before[n] != after[n]], [], "a refusal wrote something")
        return e.exception
