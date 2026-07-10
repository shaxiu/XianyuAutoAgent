import base64
import json
import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class SendImageUrlTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.myid = "3920813553"

    async def test_send_image_url_builds_xianyu_image_message(self):
        ws = FakeWebSocket()
        image_url = "https://img.alicdn.com/imgextra/test.heic"

        await self.live.send_image_url(
            ws,
            cid="63302051083",
            toid="3527919744",
            image_url=image_url,
            width=883,
            height=1920,
        )

        self.assertEqual(len(ws.sent), 1)
        msg = json.loads(ws.sent[0])
        self.assertEqual(msg["lwp"], "/r/MessageSend/sendByReceiverScope")
        self.assertEqual(msg["body"][0]["cid"], "63302051083@goofish")
        self.assertEqual(
            msg["body"][1]["actualReceivers"],
            ["3527919744@goofish", "3920813553@goofish"],
        )
        self.assertEqual(msg["body"][0]["content"]["contentType"], 101)
        self.assertEqual(msg["body"][0]["content"]["custom"]["type"], 1)

        encoded = msg["body"][0]["content"]["custom"]["data"]
        inner = json.loads(base64.b64decode(encoded).decode("utf-8"))
        self.assertEqual(inner["contentType"], 2)
        self.assertEqual(inner["atUsers"], [])
        self.assertEqual(
            inner["image"]["pics"],
            [{"height": 1920, "type": 0, "url": image_url, "width": 883}],
        )

    async def test_send_image_url_rejects_empty_url(self):
        ws = FakeWebSocket()

        with self.assertRaises(ValueError):
            await self.live.send_image_url(ws, "cid", "toid", "", 100, 100)

        self.assertEqual(ws.sent, [])


if __name__ == "__main__":
    unittest.main()
