import unittest
from unittest import mock

from backend.collector import clients


def client(interval=60.0):
    srm = object.__new__(clients.SrmClient)
    srm.interval = interval
    srm.session = mock.Mock()
    srm.session.get.return_value = mock.Mock(status_code=200, content=b"x")
    return srm


class SrmIntervalTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(clients.SrmClient, "_last", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_with_clock(self, ticks, calls):
        clock = iter(ticks)
        with mock.patch.object(clients.time, "monotonic", side_effect=lambda: next(clock)), \
                mock.patch.object(clients.time, "sleep") as sleep, \
                mock.patch.object(clients, "download_open_api_file", return_value=b"y"):
            for call in calls:
                call()
        return [c.args[0] for c in sleep.call_args_list]

    def test_every_download_waits(self):
        """공식 API 첨부 링크(srm.kepco.net)도 SRM 다운로드와 같은 간격을 둔다."""
        srm = client()
        sleeps = self.run_with_clock([1000.0, 1000.0, 1001.0, 1060.0, 1062.0, 1120.0], [
            lambda: srm.download("1"),
            lambda: srm.download_link("http://srm.kepco.net/printDownloadAttachment.do?id=2"),
            lambda: srm.download("3")])
        self.assertEqual(sleeps, [59.0, 58.0])

    def test_new_client_keeps_interval(self):
        """목록용 클라이언트 다음에 상세용을 새로 만들어도 바로 보내지 않는다."""
        first, second = client(), client()
        sleeps = self.run_with_clock([1000.0, 1000.0, 1001.0, 1060.0], [
            lambda: first.download("1"), lambda: second.download("2")])
        self.assertEqual(sleeps, [59.0])


if __name__ == "__main__":
    unittest.main()
