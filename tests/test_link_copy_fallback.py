import sys
import types
import unittest
from pathlib import Path


class _Logger:
    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


def _install_import_stubs():
    originals = {name: sys.modules.get(name) for name in ["websockets", "dotenv", "XianyuApis", "XianyuAgent", "context_manager", "xianyu_telegram_bridge", "loguru", "utils.xianyu_utils"]}

    websockets = types.ModuleType("websockets")
    sys.modules["websockets"] = websockets

    dotenv = types.ModuleType("dotenv")
    setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    setattr(dotenv, "set_key", lambda *args, **kwargs: None)
    sys.modules["dotenv"] = dotenv

    xianyu_apis = types.ModuleType("XianyuApis")
    setattr(xianyu_apis, "XianyuApis", object)
    sys.modules["XianyuApis"] = xianyu_apis

    xianyu_agent = types.ModuleType("XianyuAgent")
    setattr(xianyu_agent, "XianyuReplyBot", object)
    sys.modules["XianyuAgent"] = xianyu_agent

    context_manager = types.ModuleType("context_manager")
    setattr(context_manager, "ChatContextManager", object)
    sys.modules["context_manager"] = context_manager

    telegram_bridge = types.ModuleType("xianyu_telegram_bridge")
    setattr(telegram_bridge, "TelegramBridge", object)
    sys.modules["xianyu_telegram_bridge"] = telegram_bridge

    loguru = types.ModuleType("loguru")
    setattr(loguru, "logger", _Logger())
    sys.modules["loguru"] = loguru

    utils_pkg = types.ModuleType("utils")
    xianyu_utils = types.ModuleType("utils.xianyu_utils")
    for name in ["generate_mid", "generate_uuid", "generate_device_id"]:
        setattr(xianyu_utils, name, lambda *args, **kwargs: "stub")
    setattr(xianyu_utils, "trans_cookies", lambda *args, **kwargs: {"unb": "me"})
    setattr(xianyu_utils, "decrypt", lambda value: value)
    sys.modules.setdefault("utils", utils_pkg)
    sys.modules["utils.xianyu_utils"] = xianyu_utils
    return originals


def _restore_import_stubs(originals):
    for name, original in originals.items():
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original


_ORIGINAL_MODULES = _install_import_stubs()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402
_restore_import_stubs(_ORIGINAL_MODULES)


class LinkCopyFallbackTest(unittest.TestCase):
    def setUp(self):
        self.live = main.XianyuLive.__new__(main.XianyuLive)

    def test_detects_broken_copied_install_link(self):
        self.assertTrue(self.live.is_link_copy_or_install_issue("为什么我复制是这样的"))
        self.assertTrue(self.live.is_link_copy_or_install_issue("https://teatime-license.dahucn.top/ 授权码装不了"))
        self.assertTrue(self.live.is_link_copy_or_install_issue("这个也不行"))

    def test_detects_parse_failed_install_issue(self):
        self.assertTrue(self.live.is_parse_failed_install_issue("解析失败"))
        self.assertTrue(self.live.is_parse_failed_install_issue("安装的时候显示无法解析"))
        self.assertFalse(self.live.is_parse_failed_install_issue("为什么我复制是这样的"))

    def test_builds_concise_parse_failed_reply(self):
        reply = self.live.build_parse_failed_install_reply()
        self.assertEqual(reply, "这个一般不是脚本坏了，是领取和安装环境不一致。你在模拟器 Via 里重新领取安装，先关代理，还失败发截图我查后台")
        self.assertIn("不是脚本坏了", reply)
        self.assertIn("模拟器 Via", reply)
        self.assertIn("先关代理", reply)
        self.assertNotIn("Tampermonkey", reply)
        self.assertLessEqual(len(reply), 70)

    def test_builds_full_install_link_reply(self):
        reply = self.live.build_link_copy_or_install_reply()
        self.assertIn("https://teatime-license.dahucn.top/", reply)
        self.assertIn("Via 浏览器", reply)
        self.assertIn("Tampermonkey", reply)
        self.assertIn("https://pingzishuo.com", reply)
        self.assertIn("脚本按钮", reply)
        self.assertNotIn("饮茶网站", reply)


if __name__ == "__main__":
    unittest.main()
