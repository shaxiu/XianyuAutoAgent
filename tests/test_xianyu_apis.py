import importlib
import sys
import types
import unittest


class _Logger:
    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


class _FakeCookieJar(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class _FakeSession:
    def __init__(self, response):
        self.headers = {}
        self.cookies = _FakeCookieJar({"_m_h5_tk": "token_123"})
        self.response = response

    def post(self, *args, **kwargs):
        return self.response


class _FakeResponse:
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class XianyuApisTokenClassificationTest(unittest.TestCase):
    def setUp(self):
        self.originals = {name: sys.modules.get(name) for name in ["requests", "loguru", "utils", "utils.xianyu_utils", "XianyuApis"]}

        loguru = types.ModuleType("loguru")
        loguru.logger = _Logger()
        sys.modules["loguru"] = loguru

        utils_pkg = types.ModuleType("utils")
        sys.modules["utils"] = utils_pkg

        xianyu_utils = types.ModuleType("utils.xianyu_utils")
        xianyu_utils.generate_sign = lambda *args, **kwargs: "sign-test"
        sys.modules["utils.xianyu_utils"] = xianyu_utils

    def tearDown(self):
        for name, module in self.originals.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def import_module_with_response(self, payload):
        requests = types.ModuleType("requests")
        requests.Session = lambda: _FakeSession(_FakeResponse(payload))
        requests.cookies = types.SimpleNamespace(RequestsCookieJar=lambda: _FakeCookieJar())
        sys.modules["requests"] = requests
        sys.modules.pop("XianyuApis", None)
        return importlib.import_module("XianyuApis")

    def test_busy_rgv_token_response_is_remote_rate_limit(self):
        module = self.import_module_with_response({"ret": ["FAIL_SYS_USER_VALIDATE", "RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试"]})
        api = module.XianyuApis()

        result = api.get_token("device-test")

        self.assertEqual(result["error"], "REMOTE_RATE_LIMIT")


if __name__ == "__main__":
    unittest.main()
