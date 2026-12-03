"""첨부 내용 확인: DRM 파일 감지 (E012608455).

    python -m unittest tests.test_srm_attachment -v
"""
import unittest

from backend.collector.doc_reader import DRM_PROBLEM, document_problem


class DocumentProblemTest(unittest.TestCase):
    def test_drm_file(self):
        data = bytes.fromhex("9b2044524d4f4e45") + b"\0" * 100
        self.assertEqual(document_problem("공고문.hwp", data), DRM_PROBLEM)

    def test_normal_hwp_and_html(self):
        self.assertIsNone(document_problem("a.hwp", bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 10))
        self.assertIn("HTML", document_problem("a.hwp", b"<!DOCTYPE html><html></html>"))
