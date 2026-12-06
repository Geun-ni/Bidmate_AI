"""HWPX 표 읽기: 칸 안에 표가 있어도 바깥 표 칸이 덮어써지지 않아야 한다 (감리 기준서 E012608152 등).

    python -m unittest tests.test_doc_reader_hwpx -v
"""
import io
import unittest
import zipfile

from backend.collector import doc_reader

NS = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'


def cell(row, col, inner):
    return f'<hp:tc><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:subList>{inner}</hp:subList></hp:tc>'


def para(text):
    return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"


class NestedTableTest(unittest.TestCase):
    def test_inner_table_does_not_overwrite_outer_cell(self):
        inner = f'<hp:tbl><hp:tr>{cell(0, 0, para("용역금액"))}{cell(0, 1, para("5년이상"))}</hp:tr></hp:tbl>'
        outer = (f'<hp:tbl><hp:tr>{cell(0, 0, para("(1)상주감리원"))}'
                 f'{cell(0, 1, "<hp:p><hp:run>" + inner + "</hp:run></hp:p>")}</hp:tr></hp:tbl>')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("mimetype", "application/hwp+zip")
            z.writestr("Contents/section0.xml", f"<hs:sec {NS} xmlns:hs=\"x\"><hp:p><hp:run>{outer}</hp:run></hp:p></hs:sec>")
        lines, _ = doc_reader.read_document("a.hwpx", buf.getvalue())
        text = "\n".join(lines)
        self.assertIn("(1)상주감리원", text)  # 예전엔 안쪽 표 (0,0) 칸 '용역금액' 이 덮어써서 사라졌음
        self.assertIn("용역금액 / 5년이상", text)  # 안쪽 표 내용은 바깥 칸 글로 들어감


if __name__ == "__main__":
    unittest.main()
