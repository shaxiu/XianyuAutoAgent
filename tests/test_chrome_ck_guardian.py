import importlib.util
import sys
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "ops" / "chrome_ck_guardian.py"
spec = importlib.util.spec_from_file_location("chrome_ck_guardian", MODULE_PATH)
assert spec and spec.loader
ck = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ck
spec.loader.exec_module(ck)


class ChromeCkGuardianTest(unittest.TestCase):
    def test_merge_preserves_risk_cookie_from_old_env(self):
        new = "t=t1; unb=u1; cookie2=c2; sgcookie=sg; _m_h5_tk=tk; _m_h5_tk_enc=enc"
        old = "x5sec=oldx5; x5sectag=tag1; cna=cna1; t=old"
        merged = ck.merge_preserved_cookies(new, old)
        self.assertIn("x5sec=oldx5", merged)
        self.assertIn("x5sectag=tag1", merged)
        self.assertIn("cna=cna1", merged)
        self.assertIn("t=t1", merged)

    def test_healthy_runtime_evidence_prefers_recent_heartbeat(self):
        logs = "收到心跳响应\n"
        self.assertTrue(ck.healthy_runtime_evidence(logs))

    def test_healthy_runtime_evidence_keeps_service_healthy_after_old_risk(self):
        logs = "RGV587_ERROR\n触发风控\nToken获取成功\n连接注册完成\n收到心跳响应\n"
        self.assertTrue(ck.healthy_runtime_evidence(logs))

    def test_healthy_runtime_evidence_ignores_stale_heartbeat_before_new_risk(self):
        logs = "Token获取成功\n连接注册完成\n收到心跳响应\nRGV587_ERROR\nTOKEN_UNAVAILABLE\n"
        self.assertFalse(ck.healthy_runtime_evidence(logs))

    def test_busy_rgv_message_is_transient_not_ck_recovery(self):
        logs = "❌ 触发风控: ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试']\n"
        self.assertTrue(ck.has_transient_token_marker(logs))
        self.assertFalse(ck.has_risk_recovery_marker(logs))

    def test_transient_token_marker_does_not_trigger_recovery(self):
        logs = "Token API请求异常: NameResolutionError\nTRANSIENT_NETWORK_ERROR\n"
        self.assertTrue(ck.has_transient_token_marker(logs))
        self.assertFalse(ck.has_risk_recovery_marker(logs))

    def test_risk_marker_triggers_recovery_candidate(self):
        logs = "RGV587_ERROR\n触发风控\n"
        self.assertTrue(ck.has_risk_recovery_marker(logs))

    def test_chrome_refresh_script_reloads_goofish_front_tab(self):
        script = ck.chrome_refresh_script()
        self.assertIn("reload active tab of front window", script)
        self.assertIn("goofish.com", script)
        self.assertIn("navigated_front_tab", script)

    def test_select_chrome_refresh_window_prefers_xianyu_current_window(self):
        selected = ck.select_chrome_refresh_window([
            {"app_name": "Google Chrome", "title": "Other", "pid": 1, "window_id": 10, "bounds": {"width": 1000, "height": 700}, "on_current_space": True, "is_on_screen": True, "z_index": 50},
            {"app_name": "Google Chrome", "title": "聊天_闲鱼", "pid": 1, "window_id": 11, "bounds": {"width": 1000, "height": 700}, "on_current_space": True, "is_on_screen": True, "z_index": 10},
        ])
        self.assertEqual(selected["window_id"], 11)

    def test_restart_allowed_respects_cooldown(self):
        state = {"last_restart_at": 1000}
        self.assertFalse(ck.restart_allowed(state, now=1100))


if __name__ == "__main__":
    unittest.main()
