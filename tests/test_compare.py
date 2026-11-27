import unittest

from entityres.compare import (CLOSE, DIFFERENT, EXACT, MISSING, Code, Date, Email, Name, Number,
                               Phone, Postal, Text, edit_distance, jaro_winkler, soundex)


def level(comp, a, b):
    return comp.rate(comp.prepare(a), comp.prepare(b))


class MeasuresTest(unittest.TestCase):
    def test_soundex(self):
        for name, code in [("Robert", "R163"), ("Rupert", "R163"), ("Tymczak", "T522"),
                           ("Pfister", "P236"), ("Ashcraft", "A261")]:
            self.assertEqual(soundex(name), code, name)

    def test_edit_distance_counts_a_swap_once(self):
        self.assertEqual(edit_distance("2041", "2014"), 1)
        self.assertEqual(edit_distance("kitten", "sitting"), 3)

    def test_jaro_winkler(self):
        self.assertAlmostEqual(jaro_winkler("martha", "marhta"), 0.961, places=3)
        self.assertEqual(jaro_winkler("abc", "abc"), 1.0)


class ComparatorTest(unittest.TestCase):
    def test_missing(self):
        self.assertEqual(level(Name(), "Ann", ""), MISSING)
        self.assertEqual(level(Email(), "not an email", "a@b.org"), MISSING)

    def test_name(self):
        n = Name()
        self.assertEqual(level(n, "José", "jose"), EXACT)
        self.assertEqual(level(n, "William", "Bill"), CLOSE)
        self.assertEqual(level(n, "J.", "John"), CLOSE)
        self.assertEqual(level(n, "Mary Ann", "Mary"), CLOSE)
        self.assertEqual(level(n, "Mariam", "Miriam"), CLOSE)
        self.assertEqual(level(n, "Mark", "Mary"), DIFFERENT)
        self.assertEqual(level(n, "Sara", "Daniel"), DIFFERENT)
        self.assertEqual(level(Name({"nicknames": False}), "William", "Bill"), DIFFERENT)

    def test_text_ignores_order_punctuation_and_unit_spacing(self):
        t = Text()
        self.assertEqual(level(t, "Stainless Steel Water Bottle 750ml",
                               "Water Bottle, Stainless Steel - 750 ml"), EXACT)
        self.assertEqual(level(t, "Ceramic Mug 12oz", "Ceramic Mug 12 oz Blue"), CLOSE)
        self.assertEqual(level(t, "Bamboo Cutting Board", "Silicone Spatula"), DIFFERENT)
        self.assertEqual(level(Text({"stopwords": ["inc"]}), "Acme Inc.", "ACME"), EXACT)

    def test_email(self):
        e = Email()
        self.assertEqual(level(e, "Ann@Example.org", "ann@example.org"), EXACT)
        self.assertEqual(level(e, "annsmith@old.org", "annsmith@new.org"), CLOSE)
        self.assertEqual(level(e, "ann@old.org", "ann@new.org"), DIFFERENT)   # name too short to trust
        self.assertEqual(level(e, "annsmith@x.org", "annsmtih@x.org"), CLOSE)

    def test_phone(self):
        p = Phone()
        self.assertEqual(level(p, "+1 (312) 555-0144", "312.555.0144"), EXACT)
        self.assertEqual(level(p, "555-0144", "312-555-0144"), CLOSE)
        self.assertEqual(level(p, "123", "312-555-0144"), MISSING)

    def test_date(self):
        d = Date()
        self.assertEqual(level(d, "03/04/1964", "1964-03-04"), EXACT)
        self.assertEqual(level(d, "03/04/1964", "1964-04-03"), CLOSE)   # day and month swapped
        self.assertEqual(level(d, "1964-03-04", "1965-03-04"), CLOSE)   # one part differs
        self.assertEqual(level(d, "1964-03-04", "1980-07-21"), DIFFERENT)
        self.assertEqual(level(Date({"format": "%d/%m/%Y"}), "04/03/1964", "1964-03-04"), EXACT)

    def test_postal(self):
        z = Postal()
        self.assertEqual(level(z, "60601-2210", "60601"), EXACT)
        self.assertEqual(level(z, "60601", "60614"), CLOSE)
        self.assertEqual(level(z, "SW1A 1AA", "sw1a1aa"), EXACT)

    def test_code(self):
        c = Code()
        self.assertEqual(level(c, "WB-750-SS", "wb750ss"), EXACT)
        self.assertEqual(level(c, "LMP-2041", "LMP-2014"), CLOSE)
        self.assertEqual(level(c, "MUG-12", "MUG-12-BL"), DIFFERENT)

    def test_number(self):
        n = Number({"tolerance": 0.05})
        self.assertEqual(level(n, "$24.00", "24"), EXACT)
        self.assertEqual(level(n, "24.00", "23.99"), CLOSE)
        self.assertEqual(level(n, "24", "30"), DIFFERENT)


if __name__ == "__main__":
    unittest.main()
