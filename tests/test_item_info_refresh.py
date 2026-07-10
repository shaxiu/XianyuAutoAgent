import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class FakeContextManager:
    def __init__(self, cached_item=None, stale=False):
        self.cached_item = cached_item
        self.stale = stale
        self.saved = []
        self.age_checks = []

    def get_item_info(self, item_id):
        return self.cached_item

    def save_item_info(self, item_id, item_info):
        self.saved.append((item_id, item_info))
        self.cached_item = item_info

    def is_item_info_stale(self, item_id, ttl_seconds):
        self.age_checks.append((item_id, ttl_seconds))
        return self.stale


class FakeXianyuApis:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get_item_info(self, item_id):
        self.calls.append(item_id)
        return self.response


class ItemInfoRefreshTest(unittest.TestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.item_info_cache_ttl_seconds = 300

    def test_price_related_question_forces_item_info_refresh(self):
        cached = {"title": "旧商品", "soldPrice": "149"}
        fresh = {"title": "新商品", "soldPrice": "165"}
        self.live.context_manager = FakeContextManager(cached_item=cached, stale=False)
        self.live.xianyu = FakeXianyuApis({"data": {"itemDO": fresh}})

        item_info = self.live.get_current_item_info("item1", "L2是怎么收费的")

        self.assertEqual(item_info, fresh)
        self.assertEqual(self.live.xianyu.calls, ["item1"])
        self.assertEqual(self.live.context_manager.saved, [("item1", fresh)])

    def test_non_price_question_uses_fresh_cache_without_api_call(self):
        cached = {"title": "商品", "soldPrice": "165"}
        self.live.context_manager = FakeContextManager(cached_item=cached, stale=False)
        self.live.xianyu = FakeXianyuApis({"data": {"itemDO": {"title": "不应调用"}}})

        item_info = self.live.get_current_item_info("item1", "手机能看吗")

        self.assertEqual(item_info, cached)
        self.assertEqual(self.live.xianyu.calls, [])

    def test_stale_cache_refreshes_even_for_non_price_question(self):
        cached = {"title": "旧商品", "soldPrice": "149"}
        fresh = {"title": "新商品", "soldPrice": "165"}
        self.live.context_manager = FakeContextManager(cached_item=cached, stale=True)
        self.live.xianyu = FakeXianyuApis({"data": {"itemDO": fresh}})

        item_info = self.live.get_current_item_info("item1", "手机能看吗")

        self.assertEqual(item_info, fresh)
        self.assertEqual(self.live.xianyu.calls, ["item1"])

    def test_refresh_falls_back_to_cached_item_when_api_fails(self):
        cached = {"title": "旧商品", "soldPrice": "149"}
        self.live.context_manager = FakeContextManager(cached_item=cached, stale=True)
        self.live.xianyu = FakeXianyuApis({"error": "failed"})

        item_info = self.live.get_current_item_info("item1", "多少钱")

        self.assertEqual(item_info, cached)


if __name__ == "__main__":
    unittest.main()
