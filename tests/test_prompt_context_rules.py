import unittest
from pathlib import Path


class PromptContextRulesTest(unittest.TestCase):
    def read_prompt(self, name):
        return Path("prompts", name).read_text(encoding="utf-8")

    def test_default_prompt_has_grade_vs_full_year_disambiguation(self):
        prompt = self.read_prompt("default_prompt.txt")

        self.assertIn("一年", prompt)
        self.assertIn("全年", prompt)
        self.assertIn("优先理解为年级", prompt)
        self.assertIn("不要理解成全年班", prompt)

    def test_default_prompt_prevents_repeated_questions_for_known_info(self):
        prompt = self.read_prompt("default_prompt.txt")

        self.assertIn("不要重复追问", prompt)
        self.assertIn("已知信息", prompt)
        self.assertIn("年级、科目、班型", prompt)

    def test_price_prompt_keeps_full_year_price_only_when_explicit(self):
        prompt = self.read_prompt("price_prompt.txt")

        self.assertIn("明确说全年", prompt)
        self.assertIn("一年课程", prompt)
        self.assertIn("全年价格", prompt)
        self.assertIn("不要把一年直接当全年", prompt)


if __name__ == "__main__":
    unittest.main()

class PromptDeviceAndPurchaseRulesTest(unittest.TestCase):
    def read_prompt(self, name):
        return Path("prompts", name).read_text(encoding="utf-8")

    def test_tech_prompt_avoids_premature_purchase_push(self):
        prompt = self.read_prompt("tech_prompt.txt")

        self.assertIn("不要动不动引导拍下", prompt)
        self.assertIn("设备、APP、观看方式", prompt)
        self.assertIn("先直接解释", prompt)
        self.assertIn("只有用户明确问发货、购买、下单", prompt)

    def test_tech_prompt_clarifies_app_and_computer_wording(self):
        prompt = self.read_prompt("tech_prompt.txt")

        self.assertIn("深造播放器是观看软件/APP", prompt)
        self.assertIn("不是只限电脑端", prompt)
        self.assertIn("笔记本电脑可以", prompt)
        self.assertIn("台式机不支持", prompt)
        self.assertIn("不要说不是APP", prompt)

    def test_default_prompt_avoids_purchase_push_for_usage_questions(self):
        prompt = self.read_prompt("default_prompt.txt")

        self.assertIn("用户只是咨询课程、设备、APP、观看方式时", prompt)
        self.assertIn("不要动不动引导拍下", prompt)
        self.assertIn("先回答问题本身", prompt)


class PromptHonorificRulesTest(unittest.TestCase):
    def read_prompt(self, name):
        return Path("prompts", name).read_text(encoding="utf-8")

    def test_prompts_forbid_honorific_after_modal_particles(self):
        for name in ("default_prompt.txt", "price_prompt.txt", "tech_prompt.txt", "aftersale_prompt.txt"):
            prompt = self.read_prompt(name)
            self.assertIn("不要把您放在语气词后面", prompt, name)
            self.assertIn("禁止出现：哦您、呀您、呢您、吧您", prompt, name)
            self.assertIn("是的您", prompt, name)

    def test_prompts_say_use_you_respectfully_without_forcing_honorific_every_sentence(self):
        for name in ("default_prompt.txt", "price_prompt.txt", "tech_prompt.txt", "aftersale_prompt.txt"):
            prompt = self.read_prompt(name)
            self.assertNotIn("回复都要用您", prompt, name)
            self.assertIn("不要用你", prompt, name)
            self.assertIn("不用每句都带您", prompt, name)
            self.assertIn("不要为了用您强行把您放到句尾", prompt, name)


class PromptNonRepetitiveFollowupRulesTest(unittest.TestCase):
    def read_prompt(self, name):
        return Path("prompts", name).read_text(encoding="utf-8")

    def test_default_prompt_avoids_repeating_previous_question_after_option_answer(self):
        prompt = self.read_prompt("default_prompt.txt")

        self.assertIn("用户只回复选项", prompt)
        self.assertIn("不要复读上一轮问题", prompt)
        self.assertIn("不要重复使用我帮您问下", prompt)
        self.assertIn("好的，浅奥我确认下", prompt)

    def test_tech_prompt_avoids_repeating_tryout_request(self):
        prompt = self.read_prompt("tech_prompt.txt")

        self.assertIn("试看/试听", prompt)
        self.assertIn("用户已回答班型", prompt)
        self.assertIn("不要再次完整复述", prompt)
