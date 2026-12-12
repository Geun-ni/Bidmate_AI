"""Safety checks for evaluation LLM routing and SQLite updates."""

import sqlite3
import unittest
import json

from ai.llm_evaluation import apply, load_case, source_version, validate, validate_price_band


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE bid_notice(notice_no TEXT PRIMARY KEY, presumed_price INTEGER);
        INSERT INTO bid_notice VALUES ('N1', 1000000000);
        CREATE TABLE bid_attachment(id INTEGER PRIMARY KEY, notice_no TEXT, filename TEXT,
            doc_kind TEXT, sha256 TEXT);
        CREATE TABLE bid_document_content(attachment_id INTEGER PRIMARY KEY, read_status TEXT,
            text TEXT, rule_extracted INTEGER);
        CREATE TABLE evaluation_rule(id INTEGER PRIMARY KEY, notice_no TEXT, parent_id INTEGER,
            position INTEGER, category TEXT, item_name TEXT, rule_type TEXT, max_score REAL,
            formula TEXT, formula_source TEXT, parameters TEXT, input_key TEXT,
            rounding_digits INTEGER, rounding_mode TEXT, attachment_id INTEGER,
            source_sha256 TEXT, source_location TEXT, source_quote TEXT,
            verification_status TEXT, updated_by TEXT, extracted_at TEXT, updated_at TEXT,
            UNIQUE(notice_no,position));
        INSERT INTO bid_attachment VALUES (1,'N1','criteria.hwp','CRITERIA','hash1');
        INSERT INTO bid_document_content VALUES (1,'SUCCESS','가격 50점 / 실적 50점',0);
    """)
    return db


def row(**changes):
    result = dict(row_id=None, parent_position=None, category="PRICE", item_name="가격",
                  rule_type="FORMULA", max_score=50, formula="가격비율×50", parameters=None,
                  input_key="bid_price", rounding_digits=None, rounding_mode=None,
                  attachment_id=1, source_location="배점표", source_quote="가격 50점",
                  verification_status="UNVERIFIED")
    result.update(changes)
    return result


class EvaluationLLMTest(unittest.TestCase):
    def test_full_insert_and_source_change_guard(self):
        db = database()
        mode, sources, existing = load_case(db, "N1")
        self.assertEqual(mode, "FULL")
        version = source_version(sources, existing)
        result = {"issues": [], "rows": [row()]}
        apply(db, "N1", version, mode, result)
        saved = db.execute("SELECT verification_status,updated_by,formula FROM evaluation_rule").fetchone()
        self.assertEqual(tuple(saved), ("REVIEW", "LLM", "가격비율×50"))
        with self.assertRaisesRegex(ValueError, "Existing LLM"):
            apply(db, "N1", version, mode, result)

    def test_partial_updates_only_review_row(self):
        db = database()
        db.execute("""INSERT INTO evaluation_rule(id,notice_no,position,category,item_name,rule_type,
            verification_status,updated_by,attachment_id,source_quote)
            VALUES(10,'N1',1,'PRICE','가격','FORMULA','REVIEW','PARSER',1,'가격 50점')""")
        db.execute("""INSERT INTO evaluation_rule(id,notice_no,position,category,item_name,rule_type,
            verification_status,updated_by,attachment_id,source_quote)
            VALUES(11,'N1',2,'PERFORMANCE','실적','FIXED','UNVERIFIED','PARSER',1,'실적 50점')""")
        db.commit()
        mode, sources, existing = load_case(db, "N1")
        self.assertEqual(mode, "REVIEW")
        with self.assertRaisesRegex(ValueError, "REVIEW may update"):
            validate({"issues": [], "rows": [row(row_id=11)]}, mode, sources,
                     [dict(r) for r in db.execute("SELECT * FROM evaluation_rule")])
        apply(db, "N1", source_version(sources, existing), mode, {"issues": [], "rows": [row(row_id=10)]})
        self.assertEqual([tuple(r) for r in db.execute(
            "SELECT id,updated_by FROM evaluation_rule ORDER BY id")],
            [(10, "LLM"), (11, "PARSER")])

    def test_rejects_fabricated_quote(self):
        db = database()
        _, sources, existing = load_case(db, "N1")
        with self.assertRaisesRegex(ValueError, "Source quote"):
            validate({"issues": [], "rows": [row(source_quote="없는 근거")]}, "FULL", sources, existing)

    def test_full_draft_parent_matches_admin_save_requirement(self):
        db = database()
        self.addCleanup(db.close)
        mode, sources, existing = load_case(db, "N1")
        child = row(parent_position=1, category="PERFORMANCE", item_name="실적", source_quote="실적 50점")
        with self.assertRaisesRegex(ValueError, "parent row must be a GROUP"):
            validate({"issues": [], "rows": [row(), child]}, mode, sources, existing)
        parent = row(rule_type="GROUP", formula=None)
        validate({"issues": [], "rows": [parent, child]}, mode, sources, existing)

    def test_explicit_total_and_price_boundary_are_checked(self):
        db = database()
        self.addCleanup(db.close)
        quote = "총 배점: 100점\n가격 50점"
        band_quote = "추정가격 10억원 미만"
        db.execute("UPDATE bid_document_content SET text=?", (quote + "\n실적 50점\n" + band_quote,))
        mode, sources, existing = load_case(db, "N1")
        price = row(source_quote=quote)
        performance = row(category="PERFORMANCE", item_name="실적", source_quote="실적 50점")
        validate({"issues": [], "rows": [price, performance]}, mode, sources, existing)
        with self.assertRaisesRegex(ValueError, "stated total"):
            validate({"issues": [], "rows": [price, {**performance, "max_score": 45}]},
                     mode, sources, existing)
        band = {"max_krw": 1000000000, "max_inclusive": False, "source_quote": band_quote}
        with self.assertRaisesRegex(ValueError, "outside"):
            validate({"issues": [], "rows": [{**price, "parameters": json.dumps({"price_band": band})}, performance]},
                     mode, sources, existing, 1000000000)
        with self.assertRaisesRegex(ValueError, "quoted text"):
            validate({"issues": [], "rows": [{**price, "rounding_mode": "ROUND", "rounding_digits": 2}, performance]},
                     mode, sources, existing)

    def test_price_band_checks_both_quoted_bounds(self):
        quotes = (
            "추정가격 10억원 미만 3억원 이상인 공사",
            "추정가격이 3억 원 이상이고 10억 원 미만인 공사",
            "추정가격 3억원 이상, 추정가격 10억원 미만",
            "추정가격 10억원 미만 /\n3억원 이상인 공사",
        )
        for quote in quotes:
            band = {"min_krw": 300_000_000, "min_inclusive": True,
                    "max_krw": 1_000_000_000, "max_inclusive": False, "source_quote": quote}
            with self.subTest(quote=quote, case="valid"):
                validate_price_band(band, quote, 300_000_000)
            for changes in ({"min_krw": 400_000_000}, {"max_krw": 5_000_000_000},
                            {"min_inclusive": False}, {"max_inclusive": True}, {"min_krw": None}):
                with self.subTest(quote=quote, changes=changes):
                    with self.assertRaisesRegex(ValueError, "quoted amount or boundary"):
                        validate_price_band({**band, **changes}, quote, 500_000_000)

    def test_price_band_ignores_amounts_outside_the_price_clause(self):
        quote = "추정가격 10억원 미만인 공사. 유사공사 실적은 3억원 이상이어야 한다."
        band = {"max_krw": 1_000_000_000, "max_inclusive": False, "source_quote": quote}
        validate_price_band(band, quote, 500_000_000)


if __name__ == "__main__":
    unittest.main()
